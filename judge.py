"""Relevance judge (shadow only). After the word rule (authority.on_topic) passes a headline, a model checks
whether the headline is about a DIFFERENT object than the question. Fail-open: on any error, missing key,
quota cap, 429, timeout or bad JSON every item is KEPT (word-rule baseline). Never drops because of an error.
Every verdict, every batch's raw answer and each round's usage go to judge.jsonl (repo file, not the Actions log).
Enabled only when JUDGE_MODEL is set (shadow workflow)."""
import json
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

MODEL = os.environ.get("JUDGE_MODEL", "")            # e.g. gemini-3.5-flash-lite; empty = judge off
PROMPT_VERSION = os.environ.get("JUDGE_PROMPT", "v4")
KEY = os.environ.get("GEMINI_API_KEY", "")
BATCH = 6
MIN_GAP = 5.0                                         # seconds between calls (<=12/min; free tier 15/min)
ROUND_MAX = int(os.environ.get("JUDGE_ROUND_MAX", "8"))
DAY_MAX = int(os.environ.get("JUDGE_DAY_MAX", "300"))  # per Pacific day (Gemini RPD resets at midnight PT)
MAX_ITEMS = 12                                        # per market: at most 2 calls
LOG = os.environ.get("JUDGE_LOG", "judge.jsonl")
USAGE = os.environ.get("JUDGE_USAGE", "judge_usage.json")
_DIR = os.path.dirname(os.path.abspath(__file__))
PROMPT = open(os.path.join(_DIR, "prompts", f"judge-{PROMPT_VERSION}.txt")).read() if MODEL else ""

ROUND = {"calls": 0, "ok": 0, "fail": 0, "items": 0, "dropped": 0, "kept_failopen": 0, "markets": 0}
_last = [0.0]


def enabled() -> bool:
    return bool(MODEL and KEY and PROMPT)


def _pt_day() -> str:
    return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


def _usage() -> dict:
    try:
        return json.load(open(USAGE))
    except Exception:
        return {}


def _bump_usage():
    u = _usage()
    d = _pt_day()
    u = {d: u.get(d, 0) + 1}                          # keep only today's count
    json.dump(u, open(USAGE, "w"))


def _write(rec: dict):
    rec = {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "judge_model": MODEL,
           "prompt_version": PROMPT_VERSION, **rec}
    with open(LOG, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _call(items: list[dict]) -> tuple[dict | None, str, str]:
    """One model call. Returns ({id: result} or None, status, raw text)."""
    if ROUND["calls"] >= ROUND_MAX:
        return None, "round_cap", ""
    if _usage().get(_pt_day(), 0) >= DAY_MAX:
        return None, "day_cap", ""
    wait = MIN_GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    ROUND["calls"] += 1
    _bump_usage()
    text = PROMPT.replace("{items}", "\n".join(json.dumps(x, ensure_ascii=False) for x in items))
    body = {"contents": [{"parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    raw = ""
    for attempt in range(2):                          # one retry on 5xx ("high demand"); 4xx/429 never retried
        try:
            r = httpx.post(f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent",
                           headers={"x-goog-api-key": KEY}, json=body, timeout=60)
            if r.status_code >= 500 and attempt == 0:
                time.sleep(10)
                continue
            if r.status_code != 200:
                return None, f"http_{r.status_code}", r.text[:300]
            parts = r.json()["candidates"][0]["content"]["parts"]
            raw = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            data = json.loads(raw)
            res = data.get("results", []) if isinstance(data, dict) else data   # model sometimes returns a bare list
            out = {int(x["id"]): x for x in res if isinstance(x, dict) and "id" in x}
            return out, "ok", raw
        except Exception as e:
            return None, f"error:{type(e).__name__}", (raw or str(e))[:2000]
    return None, "http_5xx", raw


def filter_items(question: str, items: list[dict], market: str = "") -> list[dict]:
    """items: [{title,url,...}] already passed the word rule. Returns the kept ones (fail-open)."""
    if not enabled() or not items:
        return items
    ROUND["markets"] += 1
    head, tail = items[:MAX_ITEMS], items[MAX_ITEMS:]   # beyond 12 are never used (max_out 8); keep as-is
    keep = []
    for k in range(0, len(head), BATCH):
        chunk = head[k:k + BATCH]
        payload = [{"id": i, "question": question, "headline": x.get("title", ""), "url": x.get("url", "")}
                   for i, x in enumerate(chunk)]
        res, status, raw = _call(payload)
        if status == "ok":
            ROUND["ok"] += 1
        elif status not in ("round_cap", "day_cap"):
            ROUND["fail"] += 1
        _write({"type": "batch", "market": market, "question": question, "judge_status": status,
                "n": len(chunk), "raw": raw})
        for i, x in enumerate(chunk):
            v = (res or {}).get(i)
            verdict = (v or {}).get("verdict", "")
            st = status if res is not None and v is not None else (status if res is None else "missing_id")
            drop = st == "ok" and verdict == "drop"
            ROUND["items"] += 1
            if drop:
                ROUND["dropped"] += 1
            elif st != "ok":
                ROUND["kept_failopen"] += 1
            _write({"type": "verdict", "market": market, "question": question, "headline": x.get("title", ""),
                    "url": x.get("url", ""), "word_rule": "pass", "verdict": verdict or "none",
                    "changed_object": (v or {}).get("changed_object", ""), "what_instead": (v or {}).get("what_instead", ""),
                    "reason": (v or {}).get("reason", ""), "judge_status": st, "action": "drop" if drop else "keep"})
            if not drop:
                keep.append(x)
    return keep + tail


def round_summary():
    if MODEL:
        _write({"type": "round", **ROUND, "day_used": _usage().get(_pt_day(), 0), "day_max": DAY_MAX,
                "round_max": ROUND_MAX, "judge_enabled": enabled()})
