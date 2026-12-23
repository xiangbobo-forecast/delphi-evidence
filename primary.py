"""Primary, machine-readable data for Delphi markets.

Each fetcher returns a list of "data blocks":
  {"title", "url", "text", "csv" (optional), "retrieved"}
`text` holds only dated raw values that also appear at the link or in the attached CSV.
No derived arithmetic (threshold gaps, volatility): the Delphi judge struck those as
manipulation/unsupported_data on 2026-12-20.
Only free, keyless public endpoints. All failures return [] silently.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone

import httpx

UA = "Mozilla/5.0 (compatible; xiangbobo-evidence/2.0; research agent)"


def _get(url: str, **kw):
    try:
        with httpx.Client(headers={"User-Agent": UA}, timeout=20, follow_redirects=True) as c:
            r = c.get(url, **kw)
        return r if r.status_code < 400 else None
    except Exception:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _window_start(crit: str):
    """'strictly after 2026-09-30T22:09Z' or 'strictly after Wed 2026-09-30 6:09 AM CST' -> datetime UTC."""
    m = re.search(r"strictly after (?:\w{3} )?(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})(?::\d{2})?(?:\.\d+)? ?([AP]M)? ?(CST|UTC|Z)?", crit)
    if not m:
        return None
    try:
        if m.group(3):
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%Y-%m-%d %I:%M %p")
        else:
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M")
        if m.group(4) == "CST":
            from datetime import timedelta
            dt = dt - timedelta(hours=8)
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _threshold(q: str):
    m = re.search(r"\$\s?([\d,]+(?:\.\d+)?)\s*(billion|trillion|bn|k)?", q, re.I)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    v *= {"billion": 1e9, "bn": 1e9, "trillion": 1e12, "k": 1e3}.get(unit, 1)
    return v


# ---------------------------------------------------------------- crypto spot (Coinbase)
def coinbase(m: dict) -> list[dict]:
    q = m["question"]
    sym = None
    for k, s in (("bitcoin", "BTC"), ("btc", "BTC"), ("ethereum", "ETH"), ("eth ", "ETH"), ("solana", "SOL")):
        if k in q.lower() + " ":
            sym = s
            break
    if not sym:
        return []
    prod = f"{sym}-USD"
    cand = _get(f"https://api.exchange.coinbase.com/products/{prod}/candles", params={"granularity": 86400})
    if not cand:
        return []
    rows = sorted(cand.json(), key=lambda r: r[0])  # [time, low, high, open, close, volume]
    ws = _window_start(m.get("resolutionCriteria", ""))
    if ws:
        rows = [r for r in rows if r[0] >= ws.timestamp() - 86400]
    if not rows:
        return []
    # Only values that are rows of the attached CSV (the judge must find every number there).
    # No threshold arithmetic, no volatility, no 24h stats from another endpoint (that was "unsupported_data").
    day = lambda r: datetime.fromtimestamp(r[0], timezone.utc).strftime("%Y-%m-%d")
    last = rows[-1]
    hi = max(rows, key=lambda r: r[2])
    lo = min(rows, key=lambda r: r[1])
    lines = [f"Coinbase Exchange {prod} daily candles (UTC days), retrieved {_now()}, {len(rows)} rows from {day(rows[0])} to {day(last)}.",
             f"Latest row {day(last)} (day still open at retrieval): open {last[3]:,.2f}, high {last[2]:,.2f}, low {last[1]:,.2f}, close {last[4]:,.2f} USD.",
             f"Highest daily high in these rows: {hi[2]:,.2f} USD on {day(hi)}. Lowest daily low in these rows: {lo[1]:,.2f} USD on {day(lo)}."]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date_utc", "low", "high", "open", "close"])
    for r in rows:
        w.writerow([day(r), r[1], r[2], r[3], r[4]])
    return [{"title": f"Coinbase {prod} spot and daily candles (primary exchange data)",
             "url": f"https://api.exchange.coinbase.com/products/{prod}/candles?granularity=86400",
             "text": " ".join(lines), "csv": buf.getvalue(), "retrieved": _now()}]


# ---------------------------------------------------------------- US stocks (Yahoo chart API)
TICKERS = {"nvidia": "NVDA", "nvda": "NVDA", "coreweave": "CRWV", "tesla": "TSLA", "apple": "AAPL",
           "microsoft": "MSFT", "alphabet": "GOOGL", "amazon": "AMZN", "meta ": "META", "broadcom": "AVGO"}


def stocks(m: dict) -> list[dict]:
    ql = m["question"].lower() + " "
    syms = []
    for k, s in TICKERS.items():
        if k in ql and s not in syms:
            syms.append(s)
    if not syms or not any(k in ql for k in ("stock", "share price", "close above", "close below", "lower on", "higher on", "trade above", "trade below")):
        return []
    out = []
    ws = _window_start(m.get("resolutionCriteria", ""))
    caps = []
    for s in syms[:8]:
        r = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}", params={"range": "6mo", "interval": "1d"})
        if not r:
            continue
        try:
            res = r.json()["chart"]["result"][0]
            ts = res["timestamp"]
            cl = res["indicators"]["quote"][0]["close"]
            meta = res["meta"]
        except Exception:
            continue
        pts = [(datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d"), c) for t, c in zip(ts, cl) if c]
        last_d, last_c = pts[-1]
        txt = f"{s} daily closes (Yahoo Finance chart API, retrieved {_now()}): latest close {last_c:.2f} USD on {last_d}."
        # reference date in the question, e.g. "than it is on Oct 2, 2026"
        for mref in re.finditer(r"on (\w{3,9}) (\d{1,2}), (\d{4})", m["question"]):
            try:
                ref = datetime.strptime(f"{mref.group(1)[:3]} {mref.group(2)} {mref.group(3)}", "%b %d %Y").strftime("%Y-%m-%d")
                ref_c = next((c for d, c in pts if d == ref), None)
                if ref_c:
                    txt += f" Close on {ref}: {ref_c:.2f} USD."
            except Exception:
                pass
        out.append({"title": f"{s} daily closes (Yahoo Finance)", "url": f"https://finance.yahoo.com/quote/{s}/history",
                    "text": txt, "retrieved": _now(),
                    "csv": "date,close\n" + "\n".join(f"{d},{c:.2f}" for d, c in pts)})
    return out


# ---------------------------------------------------------------- Forbes real-time billionaires
def forbes(m: dict) -> list[dict]:
    q = m["question"]
    if "net worth" not in q.lower():
        return []
    r = _get("https://www.forbes.com/forbesapi/person/rtb/0/position/true.json",
             params={"fields": "personName,finalWorth,date", "limit": 15})
    if not r:
        return []
    try:
        people = r.json()["personList"]["personsLists"]
    except Exception:
        return []
    thr = _threshold(q)
    lines = []
    for p in people:
        name = p.get("personName", "")
        if any(w.lower() in name.lower() for w in re.findall(r"[A-Z][a-z]+", q) if len(w) > 3):
            v = p.get("finalWorth", 0) * 1e6
            t = f"Forbes Real-Time Billionaires (retrieved {_now()}): {name} net worth {v / 1e9:,.1f} billion USD."
            lines.append(t)
    if not lines:
        return []
    return [{"title": "Forbes Real-Time Billionaires API", "url": "https://www.forbes.com/real-time-billionaires/",
             "text": " ".join(lines), "retrieved": _now()}]


# ---------------------------------------------------------------- mortgage rates (Freddie Mac PMMS)
def pmms(m: dict) -> list[dict]:
    ql = m["question"].lower()
    if "mortgage" not in ql:
        return []
    r = _get("https://www.freddiemac.com/pmms/docs/PMMS_history.csv")
    if not r:
        return []
    rows = list(csv.reader(io.StringIO(r.text)))
    data = [x for x in rows[1:] if len(x) > 1 and x[1]]
    tail = data[-12:]
    mx = max(data[-52:], key=lambda x: float(x[1]))
    txt = (f"Freddie Mac PMMS weekly 30-year fixed average (CSV retrieved {_now()}): latest {tail[-1][1]}% for week of {tail[-1][0]}; "
           "last 12 weeks: " + ", ".join(f"{d} {v}%" for d, v, *_ in tail) +
           f". 52-week high {mx[1]}% ({mx[0]}).")
    return [{"title": "Freddie Mac Primary Mortgage Market Survey history",
             "url": "https://www.freddiemac.com/pmms/docs/PMMS_history.csv", "text": txt, "retrieved": _now(),
             "csv": "week,rate30\n" + "\n".join(f"{d},{v}" for d, v, *_ in data[-26:])}]


# ---------------------------------------------------------------- AI model releases (Hugging Face)
HF_ORGS = {"minimax": "MiniMaxAI", "moonshot": "moonshotai", "kimi": "moonshotai", "deepseek": "deepseek-ai",
           "qwen": "Qwen", "mistral": "mistralai", "zhipu": "zai-org", "glm": "zai-org"}


def huggingface(m: dict) -> list[dict]:
    ql = m["question"].lower()
    if not any(w in ql for w in ("release", "ship", "launch", "open-weights", "open weights")):
        return []
    orgs = list(dict.fromkeys(o for k, o in HF_ORGS.items() if k in ql))
    out = []
    for org in orgs[:2]:
        r = _get("https://huggingface.co/api/models", params={"author": org, "sort": "createdAt", "direction": -1, "limit": 12})
        if not r:
            continue
        rows = [(x.get("id"), (x.get("createdAt") or "")[:16].replace("T", " ")) for x in r.json()]
        txt = (f"Hugging Face API, organisation {org}, newest model repos (retrieved {_now()}): "
               + "; ".join(f"{i} created {c} UTC" for i, c in rows))
        out.append({"title": f"Hugging Face newest repos of {org}", "url": f"https://huggingface.co/{org}?sort_models=created#models",
                    "text": txt, "retrieved": _now()})
    return out


# ---------------------------------------------------------------- GitHub releases listed as data sources
def github_sources(m: dict) -> list[dict]:
    out = []
    for u in m.get("dataSources") or []:
        mm = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", u)
        if not mm:
            continue
        r = _get(f"https://api.github.com/repos/{mm.group(1)}/{mm.group(2)}/releases", params={"per_page": 8})
        if not r:
            continue
        rows = [(x.get("tag_name"), (x.get("published_at") or "")[:16]) for x in r.json()]
        out.append({"title": f"GitHub releases {mm.group(1)}/{mm.group(2)}", "url": f"https://github.com/{mm.group(1)}/{mm.group(2)}/releases",
                    "text": f"GitHub releases API (retrieved {_now()}): " + "; ".join(f"{t} published {p}" for t, p in rows),
                    "retrieved": _now()})
    return out


FETCHERS = [coinbase, stocks, forbes, pmms, huggingface, github_sources]
try:   # weather + water-level primary data (METAR, NWS forecast/CLI, PEGELONLINE, NWPS, USGS, CO-OPS), 2026-12-23
    from primary_wx import FETCHERS as WX_FETCHERS
    FETCHERS += WX_FETCHERS
except Exception:
    pass


def primary_blocks(m: dict) -> list[dict]:
    out = []
    for f in FETCHERS:
        try:
            out += f(m)
        except Exception:
            pass
    return out
