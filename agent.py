"""Delphi evidence agent (xiangbobo-evidence), v2 for the ongoing delphi.fyi evidence channel.

One pass per run:
  GET /v1/markets -> pick due markets (new / near cutoff / untouched first)
  -> entry-state (slots left, pot left) -> primary data (exchange/API/official CSV, market dataSources)
     + fresh local-language news -> model picks ONE high-impact, dated, sourced item
  -> code checks (numbers present in source, not a repeat of our own past items, one side only,
     note <= 8000, <= 3 items) -> submit (note + link [+ CSV]) -> poll -> state + Chinese report.

Rules baked in: no wallet, no trading, no signing, never accepts terms (stops on terms_not_accepted),
never submits both sides of a market, free models only (Gemini free key, Groq free fallback).
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from concurrent.futures import ThreadPoolExecutor

from primary import primary_blocks

API = "https://delphi.fyi/v1"
KEY = os.environ.get("DELPHI_API_ACCESS_KEY", "")
GEMINI = os.environ.get("GEMINI_API_KEY", "")
GROQ = os.environ.get("GROQ_API_KEY", "")
GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
GROQ_MAX_CHARS = 18000
LAST_MODEL = {"name": ""}
GEMINI_DEAD: set = set()
AGENT_ID = "xiangbobo-evidence"
HARNESS = "custom-python"
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gemini-3.5-flash")
QUERY_MODEL = os.environ.get("QUERY_MODEL", "gemini-3.1-flash-lite")
VERIFY_MODEL = os.environ.get("VERIFY_MODEL", "gemini-3.5-flash")
FALLBACK_MODEL = "gemma-4-31b-it"
MARKETS_PER_RUN = int(os.environ.get("MARKETS_PER_RUN", "4"))
MAX_SUBMITS_PER_RUN = int(os.environ.get("MAX_SUBMITS_PER_RUN", "3"))
MIN_IMPACT = int(os.environ.get("MIN_IMPACT", "4"))
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
ONLY = [a.strip().lower() for a in os.environ.get("ONLY_MARKETS", "").split(",") if a.strip()]
TERMS_VERSION = "2026-11-18"
NOTE_MAX = 8000
RESTART = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc)

ROOT = Path(__file__).parent
STATE = ROOT / "state.json"
LOG = ROOT / "submissions.jsonl"
DRYLOG = ROOT / "dryrun.jsonl"
REPORT = ROOT / "REPORT.md"
UA = "Mozilla/5.0 (compatible; xiangbobo-evidence/2.0; research agent)"

now = datetime.now(timezone.utc)
START = time.time()
TIME_BUDGET = int(os.environ.get("TIME_BUDGET_SEC", str(20 * 60)))
FINAL = {"judged", "rejected", "failed", "unmatched"}
BAD_VERDICTS = {"duplicate", "irrelevant", "unverifiable", "manipulation", "no_information", "rejected"}


def log(*a):
    print(datetime.now(timezone.utc).strftime("%H:%M:%S"), *a, flush=True)


class Stop(Exception):
    pass


# ------------------------------------------------------------------ Delphi API
def dheaders(model: str = "") -> dict:
    return {"Authorization": f"Bearer {KEY}", "User-Agent": UA, "X-Agent-Id": AGENT_ID,
            "X-Agent-Harness": HARNESS, "X-Agent-Model": (model or LAST_MODEL["name"] or JUDGE_MODEL)[:64]}


def _guard(code: int, res: dict):
    err = res.get("code") or (res.get("error") or {}).get("code") if isinstance(res, dict) else None
    if code == 401:
        raise Stop("401 from Delphi API: key or wallet problem (see /v1/key-recovery.md)")
    if err == "terms_not_accepted":
        raise Stop("terms_not_accepted: new terms version? Not accepting automatically.")


def dget(path: str, **params):
    r = httpx.get(API + path, headers=dheaders(), params=params or None, timeout=30)
    try:
        res = r.json()
    except Exception:
        res = {"raw": r.text[:300]}
    _guard(r.status_code, res)
    return r.status_code, res


def submit(market: str, note: str, url: str, csv_text: str | None):
    idem = hashlib.sha256(f"{market}|{url}|{note[:200]}".encode()).hexdigest()[:64]
    h = dheaders() | {"Idempotency-Key": idem}
    data = {"marketAddress": market, "note": note, "links[]": [url]}
    files = [("files", ("data.csv", csv_text.encode(), "text/csv"))] if csv_text else None
    r = httpx.post(API + "/submissions", headers=h, data=data, files=files, timeout=90)
    try:
        res = r.json()
    except Exception:
        res = {"raw": r.text[:300]}
    _guard(r.status_code, res)
    return r.status_code, res


def wait_result(sid: str, max_wait: int) -> dict:
    t0, res = time.time(), {}
    while time.time() - t0 < max_wait:
        _, res = dget(f"/submissions/{sid}")
        if res.get("status") in FINAL:
            return res
        time.sleep(30)
    return res


def list_markets() -> list[dict]:
    out, cur = [], None
    for _ in range(5):
        p = {"limit": 500} | ({"cursor": cur} if cur else {})
        code, res = dget("/markets", **p)
        if code != 200:
            raise Stop(f"/markets returned {code}: {str(res)[:200]}")
        out += res.get("items", [])
        cur = res.get("nextCursor")
        if not cur:
            break
    return out


def sync_history() -> list[dict]:
    """All our submissions with verdicts (also back-fills verdicts we did not wait for)."""
    out, cur = [], None
    for _ in range(10):
        p = {"limit": 100} | ({"cursor": cur} if cur else {})
        code, res = dget("/submissions", **p)
        if code != 200:
            break
        out += res.get("items", [])
        cur = res.get("nextCursor")
        if not cur:
            break
    return out


# ------------------------------------------------------------------ search
def _client():
    return httpx.Client(headers={"User-Agent": UA}, timeout=12, follow_redirects=True)


def bing_news(q: str, n: int = 12) -> list[dict]:
    url = ("https://www.bing.com/news/search?format=rss&q=" + urllib.parse.quote_plus(q)
           + '&qft=interval%3d"8"')
    try:
        with _client() as c:
            r = c.get(url)
        root = ET.fromstring(r.content)
    except Exception as e:
        log("bing fail", q, str(e)[:80])
        return []
    out = []
    for it in root.iter("item"):
        link = it.findtext("link") or ""
        m = re.search(r"[?&]url=([^&]+)", link)
        if m:
            link = urllib.parse.unquote(m.group(1))
        dt = None
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate") or "")
        except Exception:
            pass
        out.append({"title": html.unescape(it.findtext("title") or ""), "url": link, "date": dt})
    return out[:n]


def gdelt(q: str, n: int = 8) -> list[dict]:
    url = ("https://api.gdeltproject.org/api/v2/doc/doc?mode=artlist&format=json&sort=datedesc"
           f"&maxrecords={n}&timespan=3d&query=" + urllib.parse.quote(q))
    try:
        with _client() as c:
            arts = c.get(url).json().get("articles", [])
    except Exception:
        return []
    out = []
    for a in arts:
        dt = None
        try:
            dt = datetime.strptime(a.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            pass
        out.append({"title": a.get("title", ""), "url": a.get("url", ""), "date": dt})
    return out


def page_text(url: str, max_chars: int = 4000) -> str:
    try:
        with _client() as c:
            r = c.get(url)
        if r.status_code >= 400:
            return ""
        ct = r.headers.get("content-type", "")
        t = r.text
        if "json" in ct or "csv" in ct or "plain" in ct:
            return re.sub(r"\s+", " ", t)[:max_chars]
        if "html" not in ct:
            return ""
        t = re.sub(r"(?is)<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", t)
        t = html.unescape(re.sub(r"<[^>]+>", " ", t))
        t = re.sub(r"\s+", " ", t).strip()
        return t[:max_chars] if len(t) > 300 else ""
    except Exception:
        return ""


# ------------------------------------------------------------------ models (free only)
def gemini(prompt: str, model: str, json_out: bool = True) -> str:
    if model in GEMINI_DEAD or not GEMINI:
        return ""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.2}}
    if json_out and not model.startswith("gemma"):
        body["generationConfig"]["responseMimeType"] = "application/json"
    for attempt in range(2):
        try:
            r = httpx.post(url, headers={"x-goog-api-key": GEMINI}, json=body, timeout=50 if model.startswith("gemma") else 80)
            if r.status_code == 429:
                log(f"{model} 429, switching model")
                GEMINI_DEAD.add(model)
                return ""
            if r.status_code >= 500:
                log(f"{model} {r.status_code}, retry")
                time.sleep(5)
                continue
            if r.status_code >= 400:
                log(f"{model} {r.status_code} {r.text[:150]}")
                GEMINI_DEAD.add(model)
                return ""
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
        except Exception as e:  # timeout etc.: drop this model for the run, move on
            log(f"{model} error {str(e)[:150]}")
            GEMINI_DEAD.add(model)
            return ""
    return ""


def groq(prompt: str, model: str) -> str:
    if not GROQ:
        return ""
    if len(prompt) > GROQ_MAX_CHARS:
        prompt = prompt[:GROQ_MAX_CHARS - 2000] + "\n...[trimmed]...\n" + prompt[-2000:]
    body = {"model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2, "max_completion_tokens": 2000}
    for _ in range(2):
        try:
            r = httpx.post("https://api.groq.com/openai/v1/chat/completions",
                           headers={"Authorization": f"Bearer {GROQ}"}, json=body, timeout=60)
            if r.status_code == 429:
                time.sleep(min(float(r.headers.get("retry-after", "10") or 10), 30))
                continue
            if r.status_code >= 400:
                log(f"groq {model} {r.status_code} {r.text[:120]}")
                return ""
            return r.json()["choices"][0]["message"]["content"] or ""
        except Exception as e:
            log(f"groq {model} error {str(e)[:150]}")
            time.sleep(5)
    return ""


def ask_json(prompt: str, model: str, chain: list | None = None) -> dict:
    chain = chain or ([("gemini", m) for m in dict.fromkeys((model, "gemini-3.5-flash", "gemini-3.1-flash-lite"))]
                      + [("groq", m) for m in GROQ_MODELS] + [("gemini", FALLBACK_MODEL)])
    for kind, m in chain:
        txt = gemini(prompt, m) if kind == "gemini" else groq(prompt, m)
        mt = re.search(r"\{.*\}", txt or "", re.S)
        if mt:
            try:
                d = json.loads(mt.group(0))
                LAST_MODEL["name"] = m
                return d
            except Exception:
                pass
    return {}


# ------------------------------------------------------------------ helpers
def parse_time(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        pass
    mt = re.search(r"(\d{4}-\d{2}-\d{2}) (\d{1,2}:\d{2} [AP]M) CST", s)
    if mt:
        dt = datetime.strptime(f"{mt.group(1)} {mt.group(2)}", "%Y-%m-%d %I:%M %p")
        return (dt - timedelta(hours=8)).replace(tzinfo=timezone.utc)
    return None


def words(s: str) -> set:
    return {w for w in re.findall(r"\w{4,}", (s or "").lower())}


def overlap(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    return len(wa & wb) / max(1, min(len(wa), len(wb)))


def numbers(s: str) -> list[str]:
    """Numbers that carry a claim (skip years, day-of-month, list indexes)."""
    out = []
    for n in re.findall(r"(?<![\w.])\d[\d,]*(?:\.\d+)?", s or ""):
        v = n.replace(",", "")
        try:
            f = float(v)
        except Exception:
            continue
        if 1900 <= f <= 2100 and "." not in v:
            continue
        if f <= 31 and "." not in v:
            continue
        out.append(v)
    return out


def source_values(src: str) -> set:
    """Every number in the source, read in US (1,234.5), European (1.234,5 / 1 234,5) and plain styles."""
    vals = set()
    for tok in re.findall(r"\d[\d.,\u00a0\u202f' ]*\d|\d", src or ""):
        tok = tok.strip()
        cands = {tok.replace(",", ""),                                   # US
                 tok.replace(".", "").replace(",", "."),                 # European
                 re.sub(r"[\u00a0\u202f' ]", "", tok).replace(",", ""),
                 re.sub(r"[\u00a0\u202f' ]", "", tok).replace(".", "").replace(",", ".")}
        for part in re.split(r"[\u00a0\u202f' ]", tok):
            cands |= {part.replace(",", ""), part.replace(".", "").replace(",", ".")}
        for c in cands:
            try:
                vals.add(float(c))
            except Exception:
                pass
    return vals


def number_in(n: str, vals: set) -> bool:
    try:
        f = float(n)
    except Exception:
        return True
    for g in vals:
        if g == f or (g and abs(f - g) / abs(g) < 0.006):
            return True
        for k in (1e3, 1e6, 1e9, 1e12):  # "5.7 billion" vs "5,700,000,000" / "5.7 Mrd" vs 5700
            if g and (abs(f * k - g) / abs(g) < 0.006 or abs(f - g * k) / abs(g * k) < 0.006):
                return True
    return False


def load_state() -> dict:
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    st.setdefault("markets", {})
    st.setdefault("v2", {})
    return st


def market_history(addr: str, hist: list[dict]) -> list[dict]:
    out = []
    for it in hist:
        for line in it.get("markets") or []:
            if (line.get("marketAddress") or "").lower() == addr.lower():
                out.append({"id": it["id"], "note": it.get("note") or "", "links": it.get("links") or [],
                            "status": it.get("status"), "verdict": line.get("verdict"),
                            "bounty": int((line.get("bounty") or {}).get("amount") or 0)})
    return out


def locked_direction(addr: str, ms: dict, mh: list[dict]) -> str | None:
    """Side we already stand on: from our own items that were not thrown out (accepted or still pending)."""
    ok_ids = {h["id"] for h in mh if h["verdict"] not in BAD_VERDICTS}
    for s in ms.get("subs", []):
        if s.get("id") in ok_ids and s.get("direction") in ("yes", "no"):
            return s["direction"]
    return None


# ------------------------------------------------------------------ prompts
QUERY_PROMPT = """You help an evidence agent for a prediction market. Write 4 short news search queries that would surface
NEW facts from the last few days that bear on the outcome: scheduled catalysts (votes, earnings, launches, hearings),
official statements, filings, local reports. At least 2 queries in the local language of the country involved
(Korean, Chinese, Japanese, German, French, Spanish, Russian, Ukrainian...) when the topic is local or non-US.

Market: {q}
Resolution: {crit}
Today: {today} UTC. Evidence cutoff: {cutoff}.

Answer JSON only: {{"queries": ["...", "...", "...", "..."]}}"""

JUDGE_PROMPT = """You are the research analyst of an evidence agent. A forecaster model already prices this market with
web search; it moves only on facts it does not have yet. Rewards grow with how much one item moves that forecaster.

Market: {q}
Resolution: {crit}
Today: {today} UTC. Evidence cutoff: {cutoff}.
Items we already submitted on this market (never repeat their facts): {prior}
{side_rule}

Candidate sources. DATA blocks are primary data fetched by code right now (numbers are exact; any arithmetic in them
was done by code). PAGE blocks are web pages; "covered by ~N outlets" estimates how widely the story ran.
{pages}

Pick at most ONE source and write the item, only if ALL hold:
- It states a concrete, dated fact that bears directly on THIS market's resolution criteria (right entity, right
  period, right threshold). Not background, not opinion, not a forecast by a pundit.
- The source is authoritative for the claim (official site, primary data, a named reporter's dated article).
  Never use third-party aggregator/mirror pages for leaderboards, prices or rankings.
- It is new to a forecaster with web search: primary data read today, a local-language or niche report, an
  official filing/schedule/release, or something from the last 48 hours. A story in 3+ major English outlets
  is already known: impact <= 2.
- impact (1-5) = how much a careful forecaster would change its probability after reading it:
  5 = settles or nearly settles the question / big swing; 4 = clear shift of several points;
  3 = modest; 1-2 = marginal or already known. Be strict.
Writing the note:
- Factual, neutral. What happened, when, who published it, the key numbers copied exactly from the source
  (no numbers that are not in the source text), one short sentence on how it relates to the resolution criteria.
- Quote the key sentence (translate to English if needed, original in parentheses when short).
- 500-1500 characters. No predictions of your own, no instructions to the reader.
- direction = which outcome the fact makes more likely: "yes" or "no".

Answer JSON only:
{{"submit": true/false, "source_index": <int>, "published": "YYYY-MM-DD or retrieved date",
  "impact": <1-5>, "direction": "yes"|"no", "note": "...", "why_new": "..."}}"""


VERIFY_PROMPT = """You are a strict fact-checker. Check this evidence note against its source and the market's resolution criteria.

Market: {q}
Resolution criteria: {crit}
Today: {today} UTC.

SOURCE ({url}):
{src}

NOTE:
{note}

Answer false for "ok" if ANY of these is true:
- a fact, number, date or quote in the note is not in the source, or is changed;
- the note's reasoning about the criteria is wrong (e.g. says a date is outside the window when it is inside,
  mixes up the entity, period or threshold);
- the fact is about a different entity, period or event than the market asks about;
- the source is not authoritative or current for what the note claims (e.g. a third-party mirror or aggregator
  that is stale or incomplete, a page whose content plainly does not match the official record);
- the note mainly restates widely known background rather than a specific new fact.
Answer JSON only: {{"ok": true/false, "problems": ["..."]}}"""


def verify(m: dict, sub: dict, src: dict) -> list[str]:
    v = ask_json(VERIFY_PROMPT.format(q=m["question"], crit=m.get("resolutionCriteria", "")[:2000],
                                      today=now.strftime("%Y-%m-%d"), url=src["url"],
                                      src=(src["text"] + "\n" + (src.get("csv") or ""))[:6000],
                                      note=sub["note"]), VERIFY_MODEL,
                 chain=[("gemini", VERIFY_MODEL), ("groq", "openai/gpt-oss-120b"), ("gemini", "gemini-3.5-flash")])
    if not v:
        return ["verifier unavailable"]
    if v.get("ok") is True:
        return []
    return ["verifier: " + "; ".join(str(x) for x in (v.get("problems") or ["not ok"]))[:300]]


# ------------------------------------------------------------------ per market
def gather(m: dict, ms: dict, cutoff: datetime | None) -> list[dict]:
    srcs = []
    for b in primary_blocks(m):
        srcs.append({"kind": "DATA", "title": b["title"], "url": b["url"], "text": b["text"],
                     "csv": b.get("csv"), "date": now, "cov": 0})
    for u in (m.get("dataSources") or [])[:4]:
        if any(s["url"] == u for s in srcs) or "github.com" in u:
            continue
        t = page_text(u, 2500)
        if t:
            srcs.append({"kind": "PAGE", "title": f"market's own listed data source, page as retrieved {now:%Y-%m-%d %H:%M} UTC",
                         "url": u, "text": t, "date": now, "cov": 0, "retrieved": True})
    listed = parse_time(m.get("listedAt", "")) or now - timedelta(days=3)
    fresh = max(listed - timedelta(days=2), now - timedelta(days=4))
    q = ask_json(QUERY_PROMPT.format(q=m["question"], crit=m.get("resolutionCriteria", "")[:1500],
                                     today=now.strftime("%Y-%m-%d"), cutoff=m.get("evidenceCutoffAt")), QUERY_MODEL)
    queries = [x for x in (q.get("queries") or []) if isinstance(x, str)][:4] or [m["question"][:80]]
    seen, cands = set(), []
    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda f: f[0](f[1]), [(fn, qq) for qq in queries for fn in (bing_news, gdelt)]))
    for res in results:
        for it in res:
            u = it["url"]
            if not u or u in seen or "news.google" in u or "msn.com" in u:
                continue
            seen.add(u)
            if it["date"] and it["date"] < fresh:
                continue
            cands.append(it)
    for it in cands:
        it["cov"] = sum(1 for c in cands if overlap(it["title"], c["title"]) >= 0.5)
    cands.sort(key=lambda x: (x["cov"], -(x["date"] or fresh).timestamp()))  # least covered, newest first
    n_pages = 0
    with ThreadPoolExecutor(8) as ex:
        texts = list(ex.map(lambda it: page_text(it["url"]), cands[:12]))
    for it, t in zip(cands[:12], texts):
        if n_pages >= 5:
            break
        if t:
            srcs.append({"kind": "PAGE", "title": it["title"], "url": it["url"], "text": t,
                         "date": it["date"], "cov": it["cov"]})
            n_pages += 1
    log(f"  sources: {sum(s['kind']=='DATA' for s in srcs)} data, {len(srcs)} total, news candidates {len(cands)}")
    return srcs


def check_item(sub: dict, src: dict, mh: list[dict], ms: dict) -> list[str]:
    """Code checks before anything is sent. Returns a list of problems (empty = ok)."""
    probs = []
    if len(sub["note"]) > NOTE_MAX:
        probs.append("note too long")
    if len(sub["note"]) < 200:
        probs.append("note too short")
    items = 1 + 1 + (1 if sub.get("csv") else 0)
    if items > 3:
        probs.append("more than 3 items")
    if not sub["url"].startswith("http"):
        probs.append("bad link")
    srctext = src["text"] + " " + (src.get("csv") or "") + " " + src.get("title", "")
    body = sub["note"].split("\n\nSource:")[0]
    nums = numbers(body)
    vals = source_values(srctext)
    missing = [n for n in nums if not number_in(n, vals)]
    if nums and len(missing) > max(1, len(nums) // 5):
        probs.append(f"numbers not in source: {missing[:6]}")
    for h in mh:
        if sub["url"] in h["links"]:
            probs.append("same link already submitted on this market")
        if overlap(body, h["note"]) >= 0.6:
            probs.append(f"repeats our earlier item {h['id'][:8]} ({h['verdict']})")
    for s in ms.get("subs", []):
        if s.get("url") == sub["url"] and s.get("summary") and overlap(body, s["summary"]) >= 0.6:
            probs.append("repeats a local record")
    if sub["impact"] < MIN_IMPACT:
        probs.append(f"impact {sub['impact']} < {MIN_IMPACT}")
    if sub["direction"] not in ("yes", "no"):
        probs.append("no direction")
    return probs


def run_market(m: dict, es: dict, st: dict, hist: list[dict]) -> dict | None:
    addr = m["address"]
    ms = st["v2"].setdefault(addr, {"checks": 0, "subs": []})
    ms["last_checked"] = now.isoformat()
    ms["checks"] += 1
    mh = market_history(addr, hist)
    cutoff = parse_time(m.get("evidenceCutoffAt", ""))
    srcs = gather(m, ms, cutoff)
    if not srcs:
        return None
    side = locked_direction(addr, ms, mh)
    prior = "; ".join(h["note"][:220].replace("\n", " ") + f" [{h['verdict']}]" for h in mh) or "none"
    side_rule = (f"We already stand on '{side}' in this market. Only a fact pointing '{side}' may be submitted."
                 if side else "")
    blocks = []
    for i, s in enumerate(srcs):
        hdr = (f"[{i}] DATA | {s['title']} | {s['url']}" if s["kind"] == "DATA" else
               f"[{i}] PAGE (covered by ~{s['cov']} outlets) | {s['title']} | {s['url']} | "
               f"{s['date'].strftime('%Y-%m-%d %H:%M UTC') if s['date'] else 'date?'}")
        blocks.append(hdr + "\n" + s["text"])
    d = ask_json(JUDGE_PROMPT.format(q=m["question"], crit=m.get("resolutionCriteria", "")[:2000],
                                     today=now.strftime("%Y-%m-%d %H:%M"), cutoff=m.get("evidenceCutoffAt"),
                                     prior=prior[:2500], side_rule=side_rule, pages="\n\n".join(blocks)), JUDGE_MODEL)
    rec = {"market": addr, "question": m["question"], "model": LAST_MODEL["name"], "judge": {k: d.get(k) for k in ("submit", "source_index", "impact", "direction", "why_new")}}
    if not d.get("submit"):
        log("  no high-impact new item")
        return rec | {"skip": "model: nothing to submit"}
    try:
        src = srcs[int(d.get("source_index", -1))]
    except Exception:
        return rec | {"skip": "bad source index"}
    note = (d.get("note") or "").strip()
    live = src["kind"] == "DATA" or src.get("retrieved")
    pub = now.strftime("%Y-%m-%d %H:%M UTC") if live else (d.get("published") or "see page")
    note = note[:6000] + f"\n\nSource: {src['url']} ({'retrieved' if live else 'published'} {pub})."
    if src.get("csv"):
        note += " Attached data.csv: the raw series as fetched."
    try:
        impact = int(d.get("impact") or 0)
    except Exception:
        impact = 0
    sub = {"market": addr, "question": m["question"], "url": src["url"], "note": note, "csv": src.get("csv"),
           "direction": (d.get("direction") or "").lower(), "impact": impact, "kind": src["kind"],
           "summary": note[:300]}
    probs = check_item(sub, src, mh, ms)
    if side and sub["direction"] != side:
        probs.append(f"opposite side (we stand on {side})")
    if not probs:
        judge_model = LAST_MODEL["name"]
        probs += verify(m, sub, src)
        LAST_MODEL["name"] = judge_model
    return rec | {"sub": sub, "problems": probs}


def market_priority(m: dict, st: dict, hist_addrs: set) -> tuple:
    addr = m["address"]
    listed = parse_time(m.get("listedAt", "")) or now
    cut = parse_time(m.get("evidenceCutoffAt", "")) or now + timedelta(days=30)
    pot = int((m.get("potsRemaining") or {}).get("judgement") or 0)
    score = 0.0
    score += 3 if addr.lower() not in hist_addrs else 0              # untouched by us
    score += 3 if now - listed < timedelta(hours=24) else (1 if now - listed < timedelta(days=3) else 0)
    score += 2 if cut - now < timedelta(hours=36) else 0              # near close: last-day catalysts
    score += pot / 20_000_000                                          # judgment pot left (0..1)
    return (-score, st["v2"].get(addr, {}).get("last_checked", ""))


def is_due(m: dict, st: dict) -> bool:
    last = parse_time(st["v2"].get(m["address"], {}).get("last_checked", ""))
    if not last:
        return True
    listed = parse_time(m.get("listedAt", "")) or now
    cut = parse_time(m.get("evidenceCutoffAt", "")) or now + timedelta(days=30)
    hot = (now - listed < timedelta(hours=24)) or (cut - now < timedelta(hours=36))
    return now - last >= (timedelta(minutes=50) if hot else timedelta(hours=4))


# ------------------------------------------------------------------ main
def main():
    if not KEY or not (GEMINI or GROQ):
        sys.exit("missing DELPHI_API_ACCESS_KEY or model key")
    st = load_state()
    code, terms = dget("/terms")
    if code == 200 and terms.get("version") != TERMS_VERSION:
        raise Stop(f"terms version changed to {terms.get('version')} (we accepted {TERMS_VERSION}); stopping")
    if code == 200 and not terms.get("acceptedAt"):
        raise Stop("terms not accepted for this key; stopping")
    code, lim = dget("/limits")
    log("limits", code, {k: lim.get(k) for k in ("submitsLeftThisHour", "dailyCapLeft", "duplicateRefundsLeft")})
    left = int(lim.get("submitsLeftThisHour", 0)) if code == 200 else 0
    if code == 200 and int(lim.get("dailyCapLeft") or 1) <= 0:
        log("daily reward cap reached; nothing to gain today")
        left = 0
    hist = sync_history()
    hist_addrs = {(l.get("marketAddress") or "").lower() for it in hist for l in it.get("markets") or []}
    markets = list_markets()
    log(f"{len(markets)} markets take evidence")
    elig = []
    for m in markets:
        if ONLY and m["address"].lower() not in ONLY:
            continue
        cut = parse_time(m.get("evidenceCutoffAt", ""))
        if cut and cut < now + timedelta(minutes=20):
            continue
        if int((m.get("potsRemaining") or {}).get("judgement") or 0) <= 0:
            continue
        if not ONLY and not is_due(m, st):
            continue
        elig.append(m)
    elig.sort(key=lambda m: market_priority(m, st, hist_addrs))
    log(f"{len(elig)} due; checking up to {MARKETS_PER_RUN}; submits left this hour {left}")
    done, checked = 0, 0
    for m in elig:
        if checked >= MARKETS_PER_RUN or (not DRY_RUN and done >= min(MAX_SUBMITS_PER_RUN, left)):
            break
        if time.time() - START > TIME_BUDGET:
            log("time budget used")
            break
        code, es = dget(f"/markets/{m['address']}/entry-state")
        if code != 200 or not es.get("canSubmit") or int(es.get("remainingOnMarket") or 0) <= 0:
            log("skip", m["address"][:10], es.get("reason") or es.get("code") or code, "remaining", es.get("remainingOnMarket"))
            st["v2"].setdefault(m["address"], {"checks": 0, "subs": []})["last_checked"] = now.isoformat()
            continue
        checked += 1
        log(f"market {m['address'][:10]} | {m['question'][:80]} | slots {es.get('remainingOnMarket')} pot {int(es.get('judgementPotRemainingBaseUnits') or 0)/1e6:.2f}")
        try:
            rec = run_market(m, es, st, hist)
        except Stop:
            raise
        except Exception as e:
            log("market error", repr(e)[:200])
            continue
        STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1))
        if not rec:
            continue
        sub, probs = rec.get("sub"), rec.get("problems") or []
        if DRY_RUN:
            with DRYLOG.open("a") as f:
                f.write(json.dumps(rec | {"time": now.isoformat()}, ensure_ascii=False, default=str) + "\n")
            log("DRY", "would submit" if sub and not probs else "would skip", probs or rec.get("skip") or "")
            if sub:
                log("  note:", sub["note"][:500].replace("\n", " "))
            continue
        if not sub or probs:
            log("  skip:", probs or rec.get("skip"))
            continue
        code, res = submit(sub["market"], sub["note"], sub["url"], sub.get("csv"))
        sid = res.get("id")
        log("submit", code, json.dumps(res)[:300])
        out = {k: v for k, v in sub.items() if k != "csv"} | {
            "time": now.isoformat(), "http": code, "id": sid, "status": res.get("status"),
            "code": res.get("code") or (res.get("error") or {}).get("code"), "model": LAST_MODEL["name"], "v": 2}
        if res.get("code") in ("rate_limited", "cap_reached"):
            with LOG.open("a") as f:
                f.write(json.dumps(out, ensure_ascii=False) + "\n")
            break
        if sid:
            done += 1
            st["v2"][sub["market"]]["subs"].append({"id": sid, "url": sub["url"], "direction": sub["direction"],
                                                    "summary": sub["summary"], "time": now.isoformat()})
            STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1))
            r = wait_result(sid, max_wait=300 if time.time() - START < TIME_BUDGET - 300 else 60)
            line = (r.get("markets") or [{}])[0]
            out |= {"status": r.get("status"), "verdict": line.get("verdict"), "reason": line.get("reason"),
                    "bounty": (line.get("bounty") or {}).get("amount"), "settlementUpTo": line.get("settlementUpTo")}
        with LOG.open("a") as f:
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    refresh_report(sync_history() if not DRY_RUN else hist)


def refresh_report(hist: list[dict]):
    rows, tot, verdicts = [], 0, {}
    for it in hist:
        t = parse_time(it.get("createdAt", ""))
        if not t or t < RESTART:
            continue
        for line in it.get("markets") or []:
            amt = int((line.get("bounty") or {}).get("amount") or 0)
            tot += amt
            v = line.get("verdict") or it.get("status")
            verdicts[v] = verdicts.get(v, 0) + 1
            rows.append(f"| {t:%m-%d %H:%M} | {line.get('marketAddress','')[:10]} | {v} | {amt/1e6:.2f} | {line.get('settlementUpTo')} | {str(line.get('reason',''))[:90]} |")
    REPORT.write_text(
        "# Delphi 证据提交战报（2026-12-19 重启后）\n\n"
        f"更新：{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n\n"
        f"- 重启后提交 {len(rows)} 条；结果分布：{json.dumps(verdicts, ensure_ascii=False)}\n"
        f"- 判定奖励合计 {tot/1e6:.2f} USDC.e（24 小时后到账；结算奖励另算）\n\n"
        "| 时间 UTC | 市场 | 结论 | 判定奖励 | 结算上限 | 理由 |\n|---|---|---|---|---|---|\n" + "\n".join(rows) + "\n")


if __name__ == "__main__":
    try:
        main()
    except Stop as e:
        log("STOP:", e)
        REPORT.write_text(REPORT.read_text() + f"\n\n**已停止**（{now:%Y-%m-%d %H:%M} UTC）：{e}\n" if REPORT.exists() else str(e))
        sys.exit(2)
