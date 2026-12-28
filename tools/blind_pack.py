"""Build blind-review packs from dryrun.jsonl (Hark, 2026-12-28).

Each would-submit (sub present, no problems) since SINCE becomes one blind item: market question, note text,
source link, source excerpt, source time. Removed: model scores, impact, direction, why_new, check results.
Items are shuffled and numbered; the key (number -> dryrun record time/market) goes to a separate file.

usage: python tools/blind_pack.py SINCE_ISO packed_keys.json out.md [batch=5]
Writes a pack only when >= batch new items exist; appends their keys to packed_keys.json.
"""
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def excerpt(text, note, width=1200):
    if not text:
        return ""
    if len(text) <= width:
        return text
    words = set(re.findall(r"\w{4,}", note.lower()))
    best, pos = -1, 0
    for i in range(0, max(1, len(text) - width), 200):
        sc = len(words & set(re.findall(r"\w{4,}", text[i:i + width].lower())))
        if sc > best:
            best, pos = sc, i
    return ("…" if pos else "") + text[pos:pos + width] + ("…" if pos + width < len(text) else "")


def main():
    since, keyf, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    batch = int(sys.argv[4]) if len(sys.argv) > 4 else 5
    keys = json.loads(keyf.read_text()) if keyf.exists() else []
    done = {(k["time"], k["market"]) for k in keys}
    items = []
    for line in (ROOT / "dryrun.jsonl").open():
        r = json.loads(line)
        if r.get("time", "") < since or not r.get("sub") or r.get("problems"):
            continue
        if (r["time"], r["market"]) in done:
            continue
        items.append(r)
    if len(items) < batch:
        print(f"only {len(items)} new would-submit items; need {batch}")
        return
    items = items[:batch]
    random.shuffle(items)
    start = len(keys) + 1
    lines = [f"# Delphi 盲评包 第 {(start - 1) // batch + 1} 批（第 {start}–{start + batch - 1} 条）", "",
             "每条请判：accepted / 重复 / manipulation / unverifiable / irrelevant，并写一句证据。", ""]
    for i, r in enumerate(items, start):
        sub, src = r["sub"], r.get("src") or {}
        note = sub["note"].split("\n\nSource:")[0]
        lines += [f"## {i}", f"- 市场问题：{r['question']}", f"- 来源链接：{sub['url']}",
                  f"- 来源时间：{src.get('date') or '未知'}（抓取时间 {sub.get('retrieved') or r['time'][:16]}）",
                  "- 候选笔记原文：", "", "> " + note.replace("\n", "\n> "), "",
                  "- 来源原文摘录：", "", "```", excerpt(src.get("text") or sub.get("csv") or "", note), "```", ""]
        keys.append({"no": i, "time": r["time"], "market": r["market"]})
    out.write_text("\n".join(lines))
    keyf.write_text(json.dumps(keys, ensure_ascii=False, indent=1))
    print(f"wrote {out} with {batch} items")


if __name__ == "__main__":
    main()
