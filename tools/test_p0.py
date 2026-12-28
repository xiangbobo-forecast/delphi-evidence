"""Offline tests. Compile only selected functions to bypass agent startup and credentials."""
import ast
import json
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import evidence as e


def agent_functions():
    tree = ast.parse((ROOT / "agent.py").read_text())
    names = {"assess_candidate", "ask_json", "evidence_text", "run_market", "verify", "check_item"}
    tree.body = [node for node in tree.body if
                 (isinstance(node, ast.FunctionDef) and node.name in names) or
                 (isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "VERIFY_PROMPT")]
    scope = dict(vars(e), re=re, json=json, now=datetime(2026, 12, 27), NOTE_MAX=6000, MIN_IMPACT=4,
                 GROQ_MODELS=[], VERIFY_MODEL="offline", MODEL_ORDER="groq", JUDGE_MODEL="offline",
                 JUDGE_PROMPT="draft", LAST_MODEL={"name": "offline"})
    exec(compile(tree, "agent.py", "exec"), scope)
    return scope


URL = "https://example.org/results"
NOTE = 'Team A scored "9 points" on 2026-12-27.'
TEXT = "League official results 2026-12-27 Team A scored 9 points"


def review(text):
    return dict(ok=True, original=True, origin="League", problems=[], checks=[
        dict(index=0, subject=True, metric=True, date=True, unit=True, value=True,
             complete=True, spans=[text])])


class Tests(unittest.TestCase):
    def test_magnitude_suffixes(self):
        for suffix, name in zip("TBMK", ("trillion", "billion", "million", "thousand")):
            self.assertTrue(e.number_in("$3.404 " + name, e.source_values("3.404" + suffix)))
        for wrong in ("3.404 billion", "3.404", "3.404 m", "-3.404 trillion"):
            self.assertFalse(e.number_in(wrong, e.source_values("3.404T")))
        self.assertFalse(e.number_in("5 million", e.source_values("5 m")))

    def test_snapshot_footer(self):
        env = agent_functions()
        env.update(sentences=lambda body: [])
        text = "League " * 30 + "Nvidia 3.404T"
        footer = f"\n\nSource: {URL} (retrieved 2026-12-27 12:00 UTC)."
        body = "League " * 30 + '"Nvidia 3.404T" at $3.404 trillion.'
        sub = dict(url=URL, kind="PAGE", note=body + footer, impact=5, direction="yes")
        src = dict(kind="PAGE", text=text, retrieved=True)
        check = env["check_item"]
        self.assertEqual(check(sub, src, [], {}), [])
        self.assertEqual(e.review_errors(review(text), sub["note"], text), [])
        self.assertTrue(check(sub, dict(src, retrieved=False), [], {}))
        for bad in ("", footer.replace(URL, URL + "2"), footer.replace("-27", "-32")):
            self.assertTrue(check(dict(sub, note=body + bad), src, [], {}))
        data = "name,cap\nNvidia,3.404T"
        self.assertEqual(check(dict(sub, kind="DATA", csv=data, note=body.replace('"', '') + footer),
                               dict(kind="DATA"), [], {}), [])

    def test_fact_date_requires_location(self):
        note = NOTE + f"\n\nSource: {URL} (retrieved 2026-12-27 12:00 UTC)."
        sub = dict(url=URL, kind="PAGE", note=note, retrieved=True)
        for text in (TEXT.split("2026")[0] + "9 points", TEXT.replace("-12-", " 12 ")):
            self.assertTrue(e.material_errors(sub, text))
            self.assertTrue(e.review_errors(review(text), note, text + " 2026-12-27"))
        self.assertFalse(e.material_errors(sub, TEXT))

    def test_korean_date_matching(self):
        for source, claim in (("12월 2일", "12月2日"), ("12월02일에", "12월 2일"),
                              ("2026년 12월 2일", "2026-12-02"), ("12月2日", "12월 2일")):
            with self.subTest(source=source, claim=claim):
                text = TEXT.replace("2026-12-27", source)
                note = NOTE.replace("2026-12-27", claim)
                self.assertTrue(e.FACT_DATE.search(note))
                self.assertFalse(e.material_errors(dict(url=URL, kind="PAGE", note=note), text))
                self.assertFalse(e.review_errors(review(text), note, text))

    def test_korean_date_mismatch(self):
        text = TEXT.replace("2026-12-27", "2025년 12월 2일, 2026년 11월 3일")
        for claim in ("12月3日", "11월 2일", "2026-12-02", "2026年12月2日"):
            with self.subTest(claim=claim):
                note = NOTE.replace("2026-12-27", claim)
                self.assertIn("unsupported fact date", e.material_errors(
                    dict(url=URL, kind="PAGE", note=note), text))
                self.assertEqual(e.review_errors(review(text), note, text), ["unlocated date 0"])
        self.assertFalse(e.dates_located("12月2日", ["12월", "2일"]))
        self.assertFalse(e.dates_located("2月30日", ["2월 30일"]))

    def test_yearless_source(self):
        note = NOTE.replace("2026-12-27", "2026-12-02")
        for source, accepted in (("12월 2일", True), ("2025년 12월 2일", False),
                                 ("12월 2일, 2025년 12월 2일", False), ("12월 3일", False)):
            with self.subTest(source=source):
                text = TEXT.replace("2026-12-27", source)
                sub = dict(url=URL, kind="PAGE", note=note)
                self.assertEqual(not e.material_errors(sub, text), accepted)
                self.assertEqual(not e.review_errors(review(text), note, text), accepted)
        self.assertEqual(e.review_errors(review("12월 2일 Team A scored 9 points"), note,
                                         "League 2025년 12월 2일 Team A scored 9 points"),
                         ["unlocated date 0"])
        self.assertIn("2026", e.claim_numbers("2026 items on 2026-12-02"))
        self.assertFalse(e.dates_located("2026-02-29", ["2월 29일"]))

    def test_spliced_quote(self):
        for dots in ("...", "…"):
            note = '"League' + dots + '9 points"'
            self.assertIn("unmatched quote", e.material_errors(dict(url=URL, kind="PAGE", note=note), TEXT))
            self.assertTrue(e.review_errors(review(TEXT), note, TEXT))

    def test_numbers(self):
        for a, b in [("46547.68", "46300"), ("1", "1000"), ("-5", "+5"), ("+5", "5"),
                     ("4%", "4"), ("5 km", "5 kg"), ("$5", "€5"), ("-5", "5")]:
            self.assertFalse(e.number_in(a, e.source_values(b)))
        self.assertTrue(e.number_in("1 billion USD", e.source_values("$1,000,000,000")))
        self.assertTrue(e.number_in("1亿", e.source_values("100000000")))
        self.assertEqual(e.numbers("gate 9 frame 5 top 8 top 3 −2"), ["9", "5", "8", "3", "-2"])

    def test_percent_ranges(self):
        self.assertEqual(e.numbers("2026 to 3.7%"), ["2026", "3.7%"])
        self.assertEqual(e.numbers("31到57％"), ["31%", "57%"])
        self.assertEqual(e.numbers("31人到57%"), ["31人", "57%"])
        self.assertEqual(e.numbers("31和57%"), ["31", "57%"])
        self.check_rate("31到57%", "31%到57%", True)
        self.check_rate("31到57%", "31到57%", True)
        self.check_rate("31到57%", "31人到57%", False)
        self.check_rate("31", "31%到57%", False)

    def check_rate(self, note, source, supported):
        text = "League " + source
        sub = dict(url=URL, kind="DATA", note=note)
        self.assertEqual(not e.material_errors(sub, text), supported, (note, source))
        self.assertEqual(not e.review_errors(review(text), note, text), supported, (note, source))

    def test_probability(self):
        for ratio, percent, supported in [
                ("1 in 4", "25%", True), ("1 in 5", "25%", False),
                ("1 in 5", "20%", True), ("1 in 3", "33.33%", False),
                ("1 in 4", "25", False), ("1 in 4", "1 and 4", False)]:
            self.check_rate(ratio, percent, supported)
            self.check_rate(percent, ratio, supported)

    def test_separate_spans(self):
        result = review("League 1")
        result["checks"][0]["spans"].append("in 4")
        self.assertTrue(e.review_errors(result, "25%", "League 1 win in 4 games"))

    def test_formats(self):
        for a, b in [("47,159.55 USD", "47159.55"), ("$47,159.55", "47159.55"),
                     ("USD 5", "5美元"), ("5美元", "$5"), ("1,234", "1234"),
                     ("4％", "4 percent"), ("4 percent", "4%")]:
            self.assertTrue(e.number_in(a, e.source_values(b)), (a, b))
        for a, b in [("5 USD", "5 EUR"), ("$5", "EUR 5"), ("5 kg", "5 lb"),
                     ("5 lb", "5 kg"), ("1 billion USD", "1"), ("1亿", "1万"),
                     ("1", "1 billion"), ("4%", "0.04")]:
            self.assertFalse(e.number_in(a, e.source_values(b)), (a, b))

    def test_csv_rates(self):
        for header, cell, note, ok in [
            ("rate30", "7.40", "7.40%", True),
            ("rate", "7.40", "7.40", True),
            ("比率", "7.40", "7.40%", True),
            ("rate30", "7.40", "7.41%", False),
            ("rate", "7.40 美元", "7.40%", False),
            ("rate_USD", "7.40", "7.40%", False),
            ("price", "7.40", "7.40%", False),
        ]:
            with self.subTest(header=header, cell=cell, note=note):
                row = "League," + cell
                data = "item," + header + "\n" + row
                sub = dict(url=URL, kind="DATA", note=note, csv=data)
                self.assertEqual(not e.material_errors(sub, data), ok)
                self.assertEqual(not e.review_errors(review(row), note, data, attached=True), ok)

    def test_csv_rate_citation(self):
        data = "item,rate30\nLeague,7.40\nOther,7.41"
        self.assertTrue(e.review_errors(review("League,7.40"), "7.41%", data, attached=True))
        self.assertTrue(e.review_errors(review(data), "7.40%", data))

    def test_csv_currency(self):
        for header in ("price", "price_USD", "price (EUR)"):
            data = header + ",item\n47159.55,A"
            sub = dict(url=URL, kind="DATA", note="47,159.55 USD", csv=data)
            self.assertEqual(bool(e.material_errors(sub, data)), "EUR" in header)

    def test_fallback(self):
        env = agent_functions()
        calls = []
        env.update(groq=lambda *a: calls.append("groq") or "",
                   gemini=lambda *a: calls.append("gemini") or json.dumps(review(TEXT)))
        self.assertEqual(env["verify"](dict(question="Q"), dict(url=URL, note=NOTE), TEXT), [])
        self.assertEqual(calls, ["groq", "groq", "gemini"])

    def test_retry(self):
        for verdict in (review(TEXT), {"ok": False}):
            env = agent_functions()
            answers = iter([{}, {}, verdict])
            def ask(prompt, *args, **kwargs):
                if prompt == "draft":
                    return dict(submit=True, source_index=0, note="League " * 30 + NOTE,
                                impact=5, direction="yes")
                return next(answers)
            src = dict(url=URL, kind="PAGE", title="draft", text=TEXT, cov=1, date=None)
            env.update(ask_json=ask, gather=lambda *a: [src], clean_note=lambda t: (t, []),
                       page_text=lambda *a: TEXT, via_group=lambda s: "news", parse_time=lambda t: None,
                       locked_direction=lambda *a: None, market_history=lambda *a: [], sentences=lambda t: [])
            state = {"v2": {}}
            def run():
                return env["run_market"](dict(address="m", question="Q"), {}, state, [])
            for _ in range(2):
                self.assertNotIn("sub", run())
                state = json.loads(json.dumps(state))
                queued = state["v2"]["m"]["pending_review"]["sub"]
                env["gather"] = lambda *a: self.fail("redrafted")
            result = run()
            self.assertEqual(result["sub"], queued)
            self.assertEqual(bool(result["problems"]), not verdict["ok"])
            self.assertNotIn("pending_review", state["v2"]["m"])

    def test_quotes_and_missing(self):
        sub = dict(url=URL, kind="PAGE", note='“甲” 「乙」 "yes" 1 2 3 4 5 6')
        for text in ["甲 yes 1 2 3 4 5 6", "甲 乙 yes 1 2 3 4 5"]:
            self.assertTrue(e.material_errors(sub, text))
        self.assertFalse(e.material_errors(sub, "甲 乙 yes 1 2 3 4 5 6"))

    def test_body(self):
        self.assertEqual(e.visible_body('<title>8</title><div hidden>8</div><script>8</script>9'), "9")
        f = agent_functions()["evidence_text"]
        sub = dict(url=URL, kind="PAGE", note=NOTE)
        src = dict(title=TEXT, text="League", page=TEXT)
        self.assertTrue(e.material_errors(sub, f(sub, src)))
        sub["kind"] = "DATA"
        self.assertEqual(f(sub, dict(src, text=TEXT)), "")
        sub.update(csv="team,points\nA,9", note="A 9")
        self.assertFalse(e.material_errors(sub, f(sub, src, True)))
        self.assertTrue(e.material_errors(sub, "team,points"))

    def test_raw_data(self):
        env = agent_functions()
        calls = []
        def fetch(url, limit, *, raw):
            calls.append((url, raw))
            return '{"points": 9}'
        env["page_text"] = fetch
        for url in ("https://www.forbes.com/forbesapi/person/rtb/0/position/true.json?limit=15",
                    "https://huggingface.co/api/models?author=test"):
            sub = dict(url=url, kind="DATA", note="9")
            for fresh in (False, True):
                text = env["evidence_text"](sub, dict(text="8"), fresh)
                self.assertFalse(e.material_errors(sub, text))
                self.assertEqual(calls[-1], (url, True))
        self.assertEqual(len(calls), 4)

    def test_provenance(self):
        for source in ["AI-generated", "Republished from Reuters", "Originally published by X"]:
            self.assertTrue(e.policy_errors(URL, NOTE, source=source))
        self.assertTrue(e.review_errors(dict(review(TEXT), original=False), NOTE, TEXT))
        self.assertTrue(e.review_errors({"ok": True}, NOTE, TEXT))
        self.assertTrue(e.review_errors(review(TEXT), NOTE, "League"))
        self.assertFalse(e.review_errors(review(TEXT), NOTE, TEXT))
        for field in ("subject", "metric", "date", "unit", "value", "complete"):
            v = review(TEXT)
            v["checks"][0][field] = False
            self.assertTrue(e.review_errors(v, NOTE, TEXT))

    def test_final_fetch(self):
        env = agent_functions()
        note = 'League ' + 'official final results ' * 8 + NOTE
        src = dict(url=URL, title="draft title", text="OLD " + TEXT, kind="PAGE", cov=1, date=None)
        fresh = "FRESH " + TEXT
        prompts = []

        def ask(prompt, *args, **kwargs):
            if prompt == "draft":
                return dict(submit=True, source_index=0, note=note, impact=5, direction="yes")
            prompts.append(prompt)
            return review(fresh)

        env.update(ask_json=ask, gather=lambda *a: [src], clean_note=lambda t: (t, []),
                   page_text=lambda *a: fresh, via_group=lambda s: "news", parse_time=lambda t: None,
                   locked_direction=lambda *a: None, market_history=lambda *a: [], sentences=lambda t: [])
        def run():
            return env["run_market"](dict(address="m", question="League results?"), {}, {"v2": {}}, [])["problems"]
        self.assertEqual(run(), [])
        self.assertIn(fresh, prompts[0])
        self.assertNotIn("OLD", prompts[0])
        self.assertNotIn("draft title", prompts[0])
        fresh = "League 2026-12-27"
        self.assertTrue(run())
        self.assertEqual(len(prompts), 1)


if __name__ == "__main__":
    unittest.main()
