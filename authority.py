"""Authoritative-source search (Hark, 2026-12-28).

Problem seen in shadow run: for questions already settled by an official act (e.g. Korea's crypto tax delay,
passed by the National Assembly on 2026-12-02), the bot only found small sites. Two causes:
  1. news search windows are 3-8 days, so a decisive report older than that is never seen;
  2. nothing targets the big outlets / official sites of the country involved.
This module adds one extra search per market: site-restricted Bing News (no time window) over the
country's major outlets and official domains, plus global wires. Results are dated; the caller decides how old
is acceptable (AUTH_MAX_AGE_DAYS). Pure functions, no agent.py import, so replay tools can use it.
"""
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

import httpx

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

GLOBAL = ["reuters.com", "apnews.com", "bloomberg.com", "afp.com", "ft.com", "wsj.com", "nytimes.com", "bbc.com",
          "cnbc.com", "theguardian.com"]

# country -> (detect regex on question, major outlets, official domains)
COUNTRIES = {
    "KR": (r"\b(south )?korea\w*|\bseoul\b|\bkospi\b|\bupbit\b|\bbithumb\b",
           ["yna.co.kr", "kbs.co.kr", "koreaherald.com", "koreatimes.co.kr", "joongang.co.kr", "chosun.com",
            "hani.co.kr", "mk.co.kr", "hankyung.com"],
           ["korea.kr", "assembly.go.kr", "moef.go.kr", "fsc.go.kr", "bok.or.kr"]),
    "JP": (r"\bjapan\w*|\btokyo\b|\bnikkei\b|\bboj\b",
           ["nhk.or.jp", "kyodonews.net", "nikkei.com", "asahi.com", "yomiuri.co.jp", "japantimes.co.jp", "mainichi.jp"],
           ["go.jp", "boj.or.jp"]),
    "CN": (r"\bchina\b|\bchinese\b|\bbeijing\b|\bpboc\b|\bshanghai\b|\bhong kong\b",
           ["xinhuanet.com", "news.cn", "caixin.com", "scmp.com", "chinadaily.com.cn", "thepaper.cn"],
           ["gov.cn", "pbc.gov.cn", "stats.gov.cn"]),
    "UK": (r"\b(uk|u\.k\.|britain|british|england|london)\b|\bprime minister\b.*\b(starmer|burnham|labour|tory|conservative)\b|\b(starmer|burnham|sunak|badenoch|farage)\b|\bbank of england\b",
           ["bbc.co.uk", "theguardian.com", "ft.com", "thetimes.co.uk", "telegraph.co.uk", "sky.com"],
           ["gov.uk", "parliament.uk", "bankofengland.co.uk", "ons.gov.uk"]),
    "DE": (r"\bgerman\w*|\bdestatis\b|\bbundes\w*|\bberlin\b",
           ["spiegel.de", "faz.net", "dw.com", "tagesschau.de", "handelsblatt.com", "zeit.de"],
           ["destatis.de", "bundesregierung.de", "bundestag.de", "bundesbank.de"]),
    "FR": (r"\bfrance\b|\bfrench\b|\bparis\b|\binsee\b",
           ["lemonde.fr", "lefigaro.fr", "francetvinfo.fr", "lesechos.fr", "afp.com"],
           ["gouv.fr", "insee.fr", "assemblee-nationale.fr", "elysee.fr"]),
    "US": (r"\b(u\.s\.|us|united states|america\w*|federal reserve|fed|fomc|congress|senate|white house|trump|freddie mac|cpi|bls)\b",
           ["reuters.com", "apnews.com", "bloomberg.com", "cnbc.com", "wsj.com", "nytimes.com", "washingtonpost.com",
            "politico.com", "axios.com"],
           ["gov", "federalreserve.gov", "bls.gov", "congress.gov", "freddiemac.com"]),
}


def countries(question: str) -> list[str]:
    q = question.lower()
    return [cc for cc, (rx, _, _) in COUNTRIES.items() if re.search(rx, q)]


def domains_for(question: str) -> tuple[list[str], list[str]]:
    """(major outlets, official domains) for the countries the question names, plus global wires."""
    major, official = [], []
    for cc in countries(question):
        major += COUNTRIES[cc][1]
        official += COUNTRIES[cc][2]
    for d in GLOBAL:
        if d not in major:
            major.append(d)
    return major, official


def host(url: str) -> str:
    h = (urllib.parse.urlparse(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _match(h: str, d: str) -> bool:
    return h == d or h.endswith("." + d)


def authority_tier(url: str) -> str | None:
    """'official' / 'major' when the URL is on any known authoritative domain (any country), else None."""
    h = host(url)
    for _, major, official in COUNTRIES.values():
        if any(_match(h, d) for d in official):
            return "official"
    for _, major, official in COUNTRIES.values():
        if any(_match(h, d) for d in major):
            return "major"
    if any(_match(h, d) for d in GLOBAL):
        return "major"
    return None


def _bing(q: str, n: int = 12) -> list[dict]:
    url = "https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote_plus(q)   # no time window
    try:
        with httpx.Client(headers={"User-Agent": UA}, timeout=15, follow_redirects=True) as c:
            root = ET.fromstring(c.get(url).content)
    except Exception:
        return []
    out = []
    for it in root.iter("item"):
        link = it.findtext("link") or ""
        m = re.search(r"[?&]url=([^&]+)", link)
        if m:
            link = urllib.parse.unquote(m.group(1))
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate") or "")
        except Exception:
            dt = None
        out.append({"title": html.unescape(it.findtext("title") or ""), "url": link, "date": dt})
    return out[:n]


def search(question: str, queries: list[str], since: datetime | None = None, max_out: int = 8,
           bing=_bing, raw: bool = False) -> list[dict]:
    """Site-restricted news search over the question's authoritative outlets. Up to 3 Bing calls:
    local-language query on local outlets+official, English query on local+global outlets.
    Returns [{title,url,date,tier,via='authority'}], newest first, only authoritative hosts, date >= since."""
    major, official = domains_for(question)
    local = [d for cc in countries(question) for d in COUNTRIES[cc][1][:5] + COUNTRIES[cc][2][:3]]
    qs = [q for q in queries if isinstance(q, str) and q.strip()] or [question[:120]]
    # years/numbers make site-restricted searches miss reports that do not repeat them
    strip = lambda q: " ".join(w for w in q.split() if not re.fullmatch(r"\d+[년월일年月日]?|소식|news", w)) or q
    natives = [strip(q) for q in qs if re.search(r"[^\x00-\x7f]", q)][:2]   # local-language queries
    # local press wording differs from the model's: Korean media say 가상자산 (virtual assets), not 암호화폐
    for q in list(natives):
        v = q
        for a, b in SYNONYMS.items():
            v = v.replace(a, b)
        if v != q and v not in natives:
            natives.insert(0, v)
    natives = natives[:2]
    if not natives:   # model gave none (or failed): translate the English query, no model needed
        for cc in countries(question):
            if cc in LANG:
                t = translate(strip(next((q for q in qs if not re.search(r"[^\x00-\x7f]", q)), question[:120])), LANG[cc])
                if t:
                    natives = [t]
                break
    english = strip(next((q for q in qs if not re.search(r"[^\x00-\x7f]", q)), question[:120]))
    plan = [(q, local) for q in natives] if local else []
    plan.append((english, (local[:4] + major[:6]) if local else major[:8]))
    seen, out = set(), []
    for q, g in plan[:3]:
        sites = " OR ".join(f"site:{d}" for d in dict.fromkeys(g))
        for it in bing(f"{q} ({sites})"):
            t = authority_tier(it["url"])
            if not t or it["url"] in seen or (not raw and not is_article(it["url"])):
                continue
            if since and it["date"] and it["date"] < since:
                continue
            seen.add(it["url"])
            out.append(dict(it, tier=t, via="authority", rel=_rel(it["title"], question, qs)))
    # most relevant first (title words shared with the question/queries), then newest
    out.sort(key=lambda x: (-x["rel"], -(x["date"] or datetime(1970, 1, 1, tzinfo=timezone.utc)).timestamp()))
    if raw:   # unfiltered (replay compares filters on identical results)
        return out
    passed = [x for x in out if on_topic(x["title"], question, qs)]
    try:   # shadow-only relevance judge; fail-open (any problem keeps the word-rule result)
        import judge
        passed = judge.filter_items(question, passed, market=_JUDGE_MARKET[0])
    except Exception:
        pass
    return passed[:max_out]


_JUDGE_MARKET = [""]   # set by agent.py before search() so judge.jsonl rows carry the market id


_STOP = {"will", "the", "be", "of", "in", "on", "by", "a", "an", "to", "or", "and", "for", "at", "its", "than",
         "before", "after", "with", "from", "is", "this", "that", "2026", "2027", "new", "again", "any", "more",
         "least", "per", "has", "have", "are", "was", "were", "not", "who", "what", "when", "how", "into", "over",
         "under", "above", "below", "about", "his", "her", "their", "after", "official", "officially", "says",
         "say", "said", "report", "reports", "news", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
         "sep", "oct", "nov", "dec", "january", "february", "march", "april", "june", "july", "august",
         "september", "october", "november", "december"}

# Pages that are not a report of one event: live blogs, tables, data/graphics pages, tag/topic hubs.
NON_ARTICLE = re.compile(r"/(live|livecoverage|live-updates|liveblog|graphics|interactive|table|tables|standings|"
                         r"tearsheet|quote|quotes|markets/data|data|tag|tags|topic|topics|hub|video|videos|podcasts?)"
                         r"(/|$|-)|[?&]s=", re.I)


def is_article(url: str) -> bool:
    return not NON_ARTICLE.search(urllib.parse.urlparse(url).path + ("?" + urllib.parse.urlparse(url).query
                                                                         if urllib.parse.urlparse(url).query else ""))


_CJK = re.compile(r"[\uac00-\ud7a3\u3040-\u30ff\u4e00-\u9fff]{2,}")
_LAT = re.compile(r"[a-z0-9]{3,}")


def _words(s):
    return set(_LAT.findall(s.lower()) + _CJK.findall(s)) - _STOP


def _entities(question, qs):
    """Proper names: capitalized words in the question/English queries (not sentence-initial 'Will')."""
    ents = set()
    for t in [question] + [q for q in qs if not re.search(r"[^\x00-\x7f]", q)]:
        ents |= {re.sub(r"['’]s$|[.'’&-]+$", "", w.lower()) for w in re.findall(r"(?<!^)(?<![.?!] )\b[A-Z][A-Za-z0-9'’&.-]{2,}", t)}
        ents |= {w.lower() for w in re.findall(r"\b[A-Z]{2,}[0-9]*\b", t)}
    return ents - _STOP - GENERIC_CAPS


# capitalized but not a name: acronyms/titles that appear in many unrelated stories
GENERIC_CAPS = {"ipo", "ceo", "cfo", "gdp", "cpi", "ppi", "etf", "usd", "eur", "gbp", "utc", "est", "pst", "gmt",
                "q1", "q2", "q3", "q4", "fy", "yoy", "mom", "pm", "mp", "ai", "llm", "api", "app", "inc", "ltd",
                "corp", "co", "plc", "llc", "dec", "nov", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
                "oct", "after", "before", "per", "nasdaq", "nyse", "game", "match", "round", "week", "house", "bank"}


def _stem(w):
    if _CJK.fullmatch(w):
        return w
    for suf, n in (("ing", 6), ("ed", 5), ("es", 5), ("s", 4)):
        if w.endswith(suf) and len(w) >= n:
            w = w[: -len(suf)]
            if suf in ("ing", "ed") and len(w) >= 3 and w[-1] == w[-2] and w[-1] not in "aeiouls":
                w = w[:-1]          # banned -> ban, planned -> plan
            return w
    return w


def rel_detail(title, question, qs):
    """(latin content words shared, CJK words shared, latin non-entity words shared, entities shared, question has
    entities). Latin words are compared stemmed (elect/elected). For Korean/Japanese/Chinese a query word counts
    when it appears inside the title (particles and compounds stick to words there), and vice versa."""
    keys = _words(question) | {w for q in qs for w in _words(q)}
    skeys = {_stem(w) for w in keys if not _CJK.fullmatch(w)}
    ents = {_stem(e) for e in _entities(question, qs)}
    lat = {_stem(w) for w in _LAT.findall(title.lower()) if w not in _STOP} & skeys
    cjk_keys = {w for w in keys if _CJK.fullmatch(w)}
    cjk_title = set(_CJK.findall(title))
    cjk = sum(1 for k in cjk_keys if k in title or any(t in k for t in cjk_title))
    return len(lat), cjk, len(lat - ents), len(lat & ents), bool(ents)


_FOREIGN = re.compile(r"[àâçéèêëîïôûùüÿœæäöüß]|\b(le|la|les|des|du|une|et|au|aux|der|die|das|und|ein|eine|mit|von|zum|zur|el|los|las|del|y|en)\b", re.I)
_TCACHE: dict = {}


def english_title(title: str) -> str:
    """French/German/Spanish... headline -> English (no model, cached) so it can be compared with an English
    question. CJK titles are compared directly with the local-language queries instead."""
    if _CJK.search(title) or len(_FOREIGN.findall(title)) < 2:
        return title
    if title not in _TCACHE:
        try:
            r = httpx.get("https://translate.googleapis.com/translate_a/single",
                          params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": title[:300]}, timeout=10)
            _TCACHE[title] = "".join(seg[0] for seg in r.json()[0] if seg and seg[0]) or title
        except Exception:
            _TCACHE[title] = title
    return _TCACHE[title]


def on_topic(title, question, qs):
    """Checked on the headline as published (matches local-language queries) and, for a French/German/Spanish...
    headline, on its English translation too (matches the English question); either passing counts."""
    en = english_title(title)
    return _on_topic(title, question, qs) or (en != title and _on_topic(en, question, qs))


def _on_topic(title, question, qs):
    """English titles: when the question names someone/something (capitalized words), the title must share one of
    those names plus at least one more content word (a name alone is not on-topic; a topic word without the name
    is usually another story: DeepSeek IPO for an Anthropic IPO question), or 3+ shared non-name words (another
    country banning smart glasses). Questions without names: 3+ shared words. Korean/Japanese/Chinese titles:
    2 shared words, or 1 plus 1 Latin word such as GDP (not held to the English count)."""
    lat, cjk, nonent, ent, has_ents = rel_detail(title, question, qs)
    if _CJK.search(title):
        return cjk >= 2 or (cjk >= 1 and lat >= 1)
    if nonent >= 3:          # strong topic overlap even without the name ("another country bans smart glasses")
        return True
    if has_ents:
        return ent >= 1 and lat >= 2
    return lat >= 3


def _rel(title, question, qs):
    lat, cjk, *_ = rel_detail(title, question, qs)
    return lat + cjk


def translate(text: str, target: str) -> str:
    """No-model fallback for a local-language query (Google Translate public endpoint, no key)."""
    try:
        r = httpx.get("https://translate.googleapis.com/translate_a/single",
                      params={"client": "gtx", "sl": "en", "tl": target, "dt": "t", "q": text[:300]}, timeout=10)
        return "".join(seg[0] for seg in r.json()[0] if seg and seg[0])
    except Exception:
        return ""


SYNONYMS = {"암호화폐": "가상자산", "가상화폐": "가상자산", "仮想通貨": "暗号資産", "加密货币": "虚拟货币"}

LANG = {"KR": "ko", "JP": "ja", "CN": "zh-CN", "DE": "de", "FR": "fr"}
