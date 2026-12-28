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
           bing=_bing) -> list[dict]:
    """Site-restricted news search over the question's authoritative outlets. Up to 3 Bing calls:
    local-language query on local outlets+official, English query on local+global outlets.
    Returns [{title,url,date,tier,via='authority'}], newest first, only authoritative hosts, date >= since."""
    major, official = domains_for(question)
    local = [d for cc in countries(question) for d in COUNTRIES[cc][1][:5] + COUNTRIES[cc][2][:3]]
    qs = [q for q in queries if isinstance(q, str) and q.strip()] or [question[:120]]
    # years/numbers make site-restricted searches miss reports that do not repeat them
    strip = lambda q: " ".join(w for w in q.split() if not re.fullmatch(r"\d+[월일年月日]?|소식|news", w)) or q
    natives = [strip(q) for q in qs if re.search(r"[^\x00-\x7f]", q)][:2]   # local-language queries
    english = strip(next((q for q in qs if not re.search(r"[^\x00-\x7f]", q)), question[:120]))
    plan = [(q, local) for q in natives] if local else []
    plan.append((english, (local[:4] + major[:6]) if local else major[:8]))
    seen, out = set(), []
    for q, g in plan[:3]:
        sites = " OR ".join(f"site:{d}" for d in dict.fromkeys(g))
        for it in bing(f"{q} ({sites})"):
            t = authority_tier(it["url"])
            if not t or it["url"] in seen:
                continue
            if since and it["date"] and it["date"] < since:
                continue
            seen.add(it["url"])
            out.append(dict(it, tier=t, via="authority", rel=_rel(it["title"], question, qs)))
    # most relevant first (title words shared with the question/queries), then newest
    out.sort(key=lambda x: (-x["rel"], -(x["date"] or datetime(1970, 1, 1, tzinfo=timezone.utc)).timestamp()))
    return [x for x in out if x["rel"] >= 2][:max_out]


_STOP = {"will", "the", "be", "of", "in", "on", "by", "a", "an", "to", "or", "and", "for", "at", "its", "than",
         "before", "after", "with", "from", "is", "this", "that", "2026", "2027", "new", "again"}


def _words(s):
    return set(re.findall(r"[a-z0-9]{3,}|[\uac00-\ud7a3]{2,}|[\u3040-\u30ff\u4e00-\u9fff]{2,}", s.lower())) - _STOP


_CJK = re.compile(r"[\uac00-\ud7a3\u3040-\u30ff\u4e00-\u9fff]{2,}")


def _rel(title, question, qs):
    """Shared words; for Korean/Japanese/Chinese, a query word counts when it appears inside the title
    (particles and compounds stick to words there), and vice versa."""
    keys = _words(question) | {w for q in qs for w in _words(q)}
    tl = title.lower()
    n = len({w for w in _words(title) if not _CJK.fullmatch(w)} & keys)
    cjk_keys = {w for w in keys if _CJK.fullmatch(w)}
    cjk_title = set(_CJK.findall(title))
    n += sum(1 for k in cjk_keys if k in tl or any(len(t) >= 2 and t in k for t in cjk_title))
    return n
