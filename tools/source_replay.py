"""Offline check of authority.py (Hark, 2026-12-28). Never imports agent.py, never submits.

For each market question (the 87 distinct questions of the 176 old submissions + current open markets),
run the OLD news search (Bing News 8-day window + GDELT 3-day, same as agent.gather) and the NEW one
(OLD + authority.search). Metric: share of markets with at least one on-topic official/major link,
and which links. Queries: Groq gpt-oss-20b with agent's QUERY_PROMPT when GROQ_API_KEY is set, else the question.

usage: python tools/source_replay.py old_submissions.jsonl [open_markets.json] > out.txt
"""
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
import html
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import authority  # noqa: E402

NOW = datetime.now(timezone.utc)
QUERY_PROMPT = """You help an evidence agent for a prediction market. Write 4 short news search queries that would surface
NEW facts from the last few days that bear on the outcome: scheduled catalysts (votes, earnings, launches, hearings),
official statements, filings, local reports. At least 2 queries in the local language of the country involved
(Korean, Chinese, Japanese, German, French, Spanish, Russian, Ukrainian...) when the topic is local or non-US.

Market: {q}
Today: {today} UTC.

Answer JSON only: {{"queries": ["...", "...", "...", "..."]}}"""
STOP = {"will", "the", "be", "of", "in", "on", "by", "a", "an", "to", "or", "and", "for", "at", "its", "than",
        "before", "after", "with", "from", "is", "this", "that", "higher", "lower", "above", "below", "2026", "2027"}


CACHE = Path(os.environ.get("QUERY_CACHE", "/tmp/source_replay_queries.json"))
_cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}


POOL = {}
STATS = {"cache_hits": 0, "model_calls": 0, "stopped": ""}
MAX_CALLS = int(os.environ.get("REPLAY_MAX_CALLS", "90"))        # hard cap per run
MIN_REMAINING = int(os.environ.get("REPLAY_MIN_REMAINING", "10"))  # stop early when the model's daily quota gets low
LIVE_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"}  # the live bot's models: never here


def queries(q):
    # cached so reruns use identical queries and spend no model quota; the replay model is NOT one the live
    # bot uses (gpt-oss-20b has only 100 requests/day on Groq's free tier and belongs to the live bot)
    if q in _cache:
        STATS["cache_hits"] += 1
        return _cache[q]
    if STATS["stopped"] or STATS["model_calls"] >= MAX_CALLS:
        STATS["stopped"] = STATS["stopped"] or f"hard cap {MAX_CALLS}"
        return [q[:120]]
    out = _queries(q)
    if out != [q[:120]]:
        _cache[q] = out
        CACHE.write_text(json.dumps(_cache, ensure_ascii=False, indent=0))
    return out


def _queries(q):
    key = os.environ.get("GROQ_API_KEY")
    model = os.environ.get("REPLAY_QUERY_MODEL", "openai/gpt-oss-safeguard-20b")
    if model in LIVE_MODELS:
        raise SystemExit(f"{model} belongs to the live bot; pick another REPLAY_QUERY_MODEL")
    if not key:
        return [q[:120]]
    for _ in range(3):
        try:
            r = httpx.post("https://api.groq.com/openai/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                           json={"model": model, "temperature": 0.2,
                                 "response_format": {"type": "json_object"},
                                 "messages": [{"role": "user", "content": QUERY_PROMPT.format(q=q, today=NOW.date())}]},
                           timeout=60)
            STATS["model_calls"] += 1
            rem = r.headers.get("x-ratelimit-remaining-requests")
            if rem is not None and int(rem) < MIN_REMAINING:
                STATS["stopped"] = f"daily quota low ({rem} left)"
            if r.status_code == 429:
                time.sleep(min(float(r.headers.get("retry-after", 10) or 10), 30))
                continue
            qs = json.loads(r.json()["choices"][0]["message"]["content"]).get("queries") or []
            return [x for x in qs if isinstance(x, str)][:4] or [q[:120]]
        except Exception:
            time.sleep(3)
    return [q[:120]]


def bing_old(q):
    url = "https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote_plus(q) + '&qft=interval%3d"8"'
    try:
        root = ET.fromstring(httpx.get(url, headers={"User-Agent": authority.UA}, timeout=15, follow_redirects=True).content)
    except Exception:
        return []
    out = []
    for it in root.iter("item"):
        link = it.findtext("link") or ""
        m = re.search(r"[?&]url=([^&]+)", link)
        link = urllib.parse.unquote(m.group(1)) if m else link
        out.append({"title": html.unescape(it.findtext("title") or ""), "url": link})
    return out[:12]


def gdelt_old(q):
    url = ("https://api.gdeltproject.org/api/v2/doc/doc?mode=artlist&format=json&sort=datedesc&maxrecords=8"
           "&timespan=3d&query=" + urllib.parse.quote(q))
    try:
        return [{"title": a.get("title", ""), "url": a.get("url", "")}
                for a in httpx.get(url, timeout=15).json().get("articles", [])]
    except Exception:
        return []


def words(s):
    return {w for w in re.findall(r"[a-z0-9]{3,}|[\uac00-\ud7a3]{2,}|[\u4e00-\u9fff]{2,}", s.lower())} - STOP


def on_topic(title, q, qs):
    t = words(title)
    keys = words(q) | {w for x in qs for w in words(x)}
    return len(t & keys) >= 2


def auth_hits(items, q, qs):
    return [it for it in items if authority.authority_tier(it["url"]) and authority.is_article(it["url"]) and authority.on_topic(it["title"], q, qs)]


def main():
    qs_all = []
    seen = set()
    for line in open(sys.argv[1]):
        r = json.loads(line)
        if r.get("question") and r["question"] not in seen:
            seen.add(r["question"])
            qs_all.append(("old", r["question"]))
    if len(sys.argv) > 2:
        for m in json.load(open(sys.argv[2])):
            if m.get("question") and m["question"] not in seen:
                seen.add(m["question"])
                qs_all.append(("open", m["question"]))
    qs_all.sort(key=lambda gq: gq[0] != "open")   # open markets (incl. Korea) first
    done = set(os.environ.get("SKIP_FILE") and [json.loads(l)["q"] for l in open(os.environ["SKIP_FILE"]) if l.startswith("{")] or [])
    qs_all = [(g, q) for g, q in qs_all if q[:110] not in done]
    from concurrent.futures import ThreadPoolExecutor
    tot = {"old": [0, 0, 0], "open": [0, 0, 0]}

    def one(gq):
        grp, q = gq
        qs = queries(q)
        old = []
        for x in qs:
            old += bing_old(x) + gdelt_old(x)
        raw = authority.search(q, qs, since=NOW - timedelta(days=45), raw=True)
        pool = [dict(x) for x in old] + raw
        seen = set()
        pool = [x for x in pool if not (x["url"] in seen or seen.add(x["url"]))]
        auth = [x for x in pool if authority.authority_tier(x["url"])]
        v2 = [x for x in auth if authority._rel(x["title"], q, qs) >= 2]                      # previous filter
        v3 = [x for x in auth if authority.is_article(x["url"]) and authority.on_topic(x["title"], q, qs)]
        oldset = {x["url"] for x in old}
        ho = [x for x in v3 if x["url"] in oldset]
        hn = v3
        POOL[q] = {"qs": qs, "auth": [(x["url"], x["title"], str(x.get("date"))[:10], x["url"] in oldset) for x in auth]}
        return grp, ho, hn, q, v2, [x for x in v2 if x["url"] in oldset]

    with ThreadPoolExecutor(4) as ex:
      for grp, ho, hn, q, v2, v2o in ex.map(one, qs_all):
          tot[grp][0] += 1
          tot[grp][1] += bool(ho)
          tot[grp][2] += bool(hn)
          print(json.dumps({"grp": grp, "q": q[:110], "cc": authority.countries(q), "old_hit": bool(ho),
                            "new_hit": bool(hn), "old_n": len(ho), "new_n": len(hn),
                            "new_links": [(x["url"][:90], str(x.get("date"))[:10], x["title"][:90]) for x in hn[:3]],
                          "v2_hit": bool(v2), "v2_old_hit": bool(v2o),
                          "v2_links": [(x["url"][:90], str(x.get("date"))[:10], x["title"][:90]) for x in v2[:3]]}, ensure_ascii=False),
                flush=True)
    print("QUERY_STATS", json.dumps(STATS))
    Path(os.environ.get("POOL_OUT", "/tmp/source_replay_pool.json")).write_text(json.dumps(POOL, ensure_ascii=False))
    for g, (n, a, b) in tot.items():
        if n:
            print(f"SUMMARY {g}: markets {n}, old major/official on-topic hit {a} ({a/n:.0%}), new {b} ({b/n:.0%})")


if __name__ == "__main__":
    main()
