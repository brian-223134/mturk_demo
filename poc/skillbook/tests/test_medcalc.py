"""Pilot on clinical calculations: answers, edge items, the two Playbook formats and the order of the run (no API calls)."""
import json

import pytest

from sb import medcalc as K


def item(calc, i, edge=False, gold="10", low="9.5", high="10.5", template=False, score=False):
    return {"id": f"{calc}{i}", "calc": calc, "group": f"{calc}{i}", "note": f"note {calc}{i}", "question": f"value by {calc}?", "gold": gold, "low": low,
            "high": high, "solution": f"working {calc}{i}", "edge": edge, "typo": False, "template": template, "score": score}


def test_answers_are_compared_as_numbers_within_the_tolerance():
    x = item("A", 1)
    assert K.right(x, 10.4) and K.right(x, "9.6 mL/min") and not K.right(x, "10.6") and not K.right(x, None) and not K.right(x, "none")
    assert K.right({"low": "-3.8", "high": "-4.2"}, "-4") and K.right({"low": "1200", "high": "1300"}, "1,250")
    assert K.parse('{"steps": "a", "answer": 3}') == {"steps": "a", "answer": 3}
    assert K.parse('{"steps": "broken "quote"", "answer": "7.5"}')["answer"] == "7.5"


def test_an_edge_item_has_a_step_that_is_rare_for_its_calculator(tmp_path):
    head = "Row Number,Calculator Name,Category,Note Type,Patient Note,Question,Ground Truth Answer,Lower Limit,Upper Limit,Ground Truth Explanation"
    usual = lambda i: f"{i},A,risk,Extracted,note {i},q,1,1,1,The patient's weight is {40 + i} kg."
    rows = [usual(i) for i in range(19)] + ["19,A,risk,Extracted,note 19,q,1,1,1,The patient's weight is 120 lbs so this converts to 54 kg."]
    (tmp_path / "t.csv").write_text("\n".join([head, *rows]))
    got = K.load(tmp_path / "t.csv")["A"]
    assert [x["edge"] for x in got] == [False] * 19 + [True] and got[0]["score"]


def test_a_unit_typo_taken_literally_is_found_but_real_conversions_are_not():
    typo = "The concentration value of 129.0 mg sodium/dL converts to 56.111 mEq sodium/L.  The concentration of glucose is 150.0 mg/dL."
    assert K.unit_typo("Sodium Correction", typo) and not K.unit_typo("Fractional Excretion of Sodium", typo)
    assert K.unit_typo("Calcium Correction", "3.2 mg albmumin/dL converts to 0.0032 g albmumin/dL.")
    assert not K.unit_typo("MELD", "142.0 µmol creatinine/L converts to 1.606 mg creatinine/dL. 138.0 mmol sodium/L converts to 138.0 mEq sodium/L.")


def test_the_specification_brings_the_calculators_it_uses_but_no_helpers(tmp_path):
    (tmp_path / "name_to_python.json").write_text(json.dumps({"1": {"calculator name": "A", "file path": "x/a.py"}}))
    (tmp_path / "a.py").write_text("import b\nfrom rounding import round_number\n\ndef a(): return b.b()\n")
    (tmp_path / "b.py").write_text("def b(): return 2\n")
    (tmp_path / "rounding.py").write_text("def round_number(): ...\n")
    assert K.spec("A", tmp_path) == "def a(): return b.b()\n\ndef b(): return 2"


def test_no_note_is_shared_and_new_calculators_are_never_learned():
    by = {f"{kind}{n:02}": [item(f"{kind}{n:02}", i, edge=i % 5 == 0, score=kind == "S") for i in range(60)] for kind in "SE" for n in range(15)}
    by["T"] = [item("T", i, template=True) for i in range(60)]
    by["S00"] = [{**x, "group": "same note"} if i < 3 else x for i, x in enumerate(by["S00"])]
    d = K.split(by, {c: "x" * (K.MAX_SPEC + 1) if c == "E00" else "x" for c in by})
    learned = [x for r in d["rounds"] for x in r]
    assert len(d["learned"]) == 20 and len(d["new"]) == 8 and not {"T", "E00"} & set(d["learned"] + d["new"])
    assert [len(r) for r in d["rounds"]] == [40] * 3 and all(sum(x["edge"] for x in r) == 20 for r in d["rounds"])
    assert not {x["group"] for x in learned} & {x["group"] for x in d["eval"]} and {x["calc"] for x in learned} == set(d["learned"])
    assert len(d["eval"]) == 28 * K.EVAL and max(sum(x["edge"] for x in d["eval"] if x["calc"] == c) for c in d["learned"]) == K.EVAL_EDGE


BOOK = [{"rid": "K1", "kind": "general", "calculator": None, "when": None, "do": "use admission values", "why": None},
        {"rid": "K2", "kind": "calculator", "calculator": "A", "when": None, "do": "factor 0.85 for women", "why": None},
        {"rid": "K3", "kind": "edge", "calculator": "A", "when": "age is in months", "do": "treat as a child", "why": "water share differs"}]


def test_knowledge_about_a_calculator_is_shown_only_with_its_items():
    a, b = K.view("cases", BOOK, "A"), K.view("cases", BOOK, "B")
    assert "0.85" in a and "- When age is in months: treat as a child (Why: water share differs)" in a and "admission" in a
    assert b == "## General\n- use admission values"
    text = K.prompt(item("A", 1), a, "CODE")
    assert text.index("# Playbook") < text.index("CODE") < text.index("note A1") and "# Playbook" not in K.prompt(item("A", 1))


def test_one_item_supports_an_edge_case_but_not_a_general_principle():
    edits = [{"op": "add", "kind": "general", "do": "too thin", "items": [1]}, {"op": "add", "kind": "general", "calculator": "A", "do": "fine", "items": [1, 2]},
             {"op": "add", "kind": "edge", "calculator": "A", "when": "w", "do": "d", "items": [3]}, {"op": "add", "kind": "edge", "calculator": "Z", "do": "d", "items": [3]},
             {"op": "revise", "id": "K2", "do": "factor 0.742"}, {"op": "remove", "id": "K3"}, {"op": "remove", "id": "K9"}]
    book, notes = K.apply_cases(BOOK, edits, {"A"})
    assert [(e["rid"], e["kind"], e["calculator"], e["do"]) for e in book] == [("K1", "general", None, "use admission values"), ("K2", "calculator", "A", "factor 0.742"),
                                                                               ("K4", "general", None, "fine"), ("K5", "edge", "A", "d")]
    assert len(notes) == 3 and BOOK[1]["do"] == "factor 0.85 for women"


@pytest.mark.parametrize("fmt,reply", [("cases", {"op": "add", "kind": "edge", "calculator": "A", "when": "w", "do": "d", "items": [1]}),
                                       ("rules", {"op": "add", "text": "d", "items": [1, 2]})])
def test_edits_that_cost_right_answers_are_dropped(fmt, reply):
    items = [item("A", i) for i in range(4)]
    seen = []

    def answers(xs, f, book, name):                          # one right without a Playbook; the first Playbook helps, the second hurts
        n = {0: 1, 1: 3, 2: 2}[len(book)]
        return [{"steps": "s", "answer": 10 if i < n else 0} for i in range(len(xs))]
    log = K.learn(fmt, [items, items], answers, lambda text, name: seen.append(text) or {"edits": [reply]}, say=lambda *_: None)
    assert [(r["right_before"], r["right_after"], r["kept"], len(r["book"])) for r in log] == [(1, 3, True, 1), (3, 2, False, 1)]
    assert "working A3" in seen[0] and "agent's answer: 0" in seen[0]


def test_the_run_measures_the_four_conditions_before_the_extras(tmp_path, monkeypatch, capsys):
    ev = [item("A", i, edge=i == 0) for i in range(4)] + [item("N", i) for i in range(2)]
    order = []

    def answer(self, items, fmt="none", book=(), tag="", with_spec=False):
        order.append((tag, len(items)))
        if tag == "eval/spec_cases":
            raise K.debate.CapReached("cap")
        good = with_spec or fmt == "cases"
        return [{"steps": "s", "answer": 10 if good or x["id"].endswith("1") else 0} for x in items]
    monkeypatch.setattr(K, "OUT", tmp_path)
    monkeypatch.setattr(K, "read_jsonl", lambda path: [])
    monkeypatch.setattr(K, "prepare", lambda: ({"learned": ["A"], "new": ["N"], "rounds": [[item("A", 8), item("A", 9)]] * 3, "eval": ev}, {}))
    monkeypatch.setattr(K.Agent, "answer", answer)
    monkeypatch.setattr(K.Agent, "generate", lambda self, text, name: {"edits": [{"op": "add", "text": "t", "items": [1, 2]}] if name.startswith("rules") else [
        {"op": "add", "kind": "calculator", "calculator": "A", "do": "d", "items": [1]}]})
    K.run(1.8)
    evals = [t for t in order if t[0].startswith("eval/")]
    assert evals == [("eval/none", 6), ("eval/spec", 6), ("eval/rules", 6), ("eval/cases", 6), ("eval/cases_1", 4), ("eval/spec_cases", 4)]
    K.report()
    out = capsys.readouterr().out
    assert "stopped: cap" in out and "cases - none\n    learned              +75.0%" in out and "cases_2" not in out.split("accuracy")[1]
