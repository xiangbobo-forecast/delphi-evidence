"""Run from any directory. Only read archived inputs, never initialize agent.py."""
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evidence import numbers, policy_errors, material_errors, review_errors


def replay(row, log):
    body = row["note"].rsplit("  Source:", 1)[0]
    errors = policy_errors(row["link"], body, bool(log.get("csv")), log.get("question", ""))
    if errors:
        return "REJECT", ", ".join(errors)
    text = log.get("csv") or log.get("fresh_text")
    if not text or not log.get("kind"):
        return "UNKNOWN", "missing original evidence or kind"
    sub = dict(log, note=body, url=row["link"])
    errors = material_errors(sub, text)
    if errors:
        return "REJECT", ", ".join(errors)
    if not log.get("review"):
        return "UNKNOWN", "missing structured review"
    errors = review_errors(log["review"], body, text, attached=bool(sub.get("csv")))
    return ("REJECT", ", ".join(errors)) if errors else ("PASS", "verified")


def main():
    with (ROOT.parent / "delphi_submissions_all_2026-12-27.csv").open(newline="") as f:
        rows = sorted(csv.DictReader(f), key=lambda r: r["created_beijing"])
    with (ROOT / "submissions.jsonl").open() as f:
        logs = {s.get("id"): s for s in map(json.loads, f)}
    assert len(rows) == len({r["submission_id"] for r in rows}) == 176
    stats = defaultdict(Counter)
    results = {}
    matched = 0
    for row in rows:
        uid = row["submission_id"]
        matched += uid in logs
        state, reason = replay(row, logs.get(uid, {}))
        nums = numbers(row["note"].rsplit("  Source:", 1)[0])
        results[uid[:8]] = state, nums
        label = row["verdict"] or row["status"]
        if label == "accepted":
            label += "/" + (row["zero_pay_reason"] or "paid")
        for group in [label, "ALL", row["manip_category"]]:
            if group:
                stats[group][state] += 1
        print(uid, label, state, reason, nums)
    print("matched", matched)
    print("group total PASS REJECT UNKNOWN REJECT/total")
    for label, counts in sorted(stats.items()):
        print(label, counts.total(), counts["PASS"], counts["REJECT"], counts["UNKNOWN"],
              f'{counts["REJECT"]/counts.total():.2%}')
    for key in "7f1deb3d 6baa44fa eacb9a6f 6b4e8e5e e02a7878 736d03cd".split():
        assert results[key][0] == "REJECT", key
    assert {"8", "3"} <= set(results["7f1deb3d"][1])
    assert {"9", "5"} <= set(results["6baa44fa"][1])
    assert results["aebf182d"][0] == "UNKNOWN"


if __name__ == "__main__":
    main()
