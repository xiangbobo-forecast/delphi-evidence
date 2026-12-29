"""Reproduce the offline judge eval on the frozen 157-candidate set with the bot's own key (Actions secret).
Only the 102 word-rule passes are sent; metrics over all 157 (same as README). Writes tools/data/judge-repro.json."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("JUDGE_LOG", "judge-repro.jsonl")
os.environ.setdefault("JUDGE_ROUND_MAX", "24")
import judge
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
S = json.load(open(f"{D}/eval-set-157.json"))
J = [r for r in S if r["in_judge_set"]]
verd = {}
for k in range(0, len(J), 6):
    chunk = J[k:k + 6]
    res, st, raw = judge._call([{"id": r["id"], "question": r["question"], "headline": r["headline"], "url": r["url"]} for r in chunk])
    judge._write({"type": "repro_batch", "ids": [r["id"] for r in chunk], "judge_status": st, "raw": raw})
    for r in chunk:
        v = (res or {}).get(r["id"])
        verd[r["id"]] = (v or {}).get("verdict", "unavailable") if res is not None else "unavailable:" + st
def drop(i): return verd.get(i) == "drop"
passed = [r for r in S if r["in_judge_set"] and not drop(r["id"])]
mk = {}
for r in passed: mk.setdefault(r["market_id"], []).append(r["label"] == "on")
J_on = [r for r in J if r["label"] == "on"]
out = dict(model=judge.MODEL, prompt=judge.PROMPT_VERSION, calls=judge.ROUND["calls"],
    judged=len(J), unavailable=sum(str(v).startswith("unavailable") for v in verd.values()),
    verdicts={v: list(verd.values()).count(v) for v in set(verd.values())},
    leak=[r["id"] for r in passed if r["label"] == "off"],
    new_kills=[r["id"] for r in J_on if drop(r["id"])],
    mk_on=sum(any(v) for v in mk.values()), mk_off_only=sum(not any(v) for v in mk.values()),
    confusion=dict(keep_on=sum(not drop(r["id"]) for r in J_on), drop_on=sum(drop(r["id"]) for r in J_on),
                   keep_off=sum(not drop(r["id"]) for r in J if r["label"] == "off"), drop_off=sum(drop(r["id"]) for r in J if r["label"] == "off")),
    per_item=verd)
json.dump(out, open(f"{D}/judge-repro.json", "w"), ensure_ascii=False, indent=1)
print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in out.items() if k != "per_item"}, ensure_ascii=False))
