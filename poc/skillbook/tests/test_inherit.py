"""Starting a task with the Playbooks of the other tasks: what is labeled, with which rules, and how many expert labels are needed (no API calls)."""
import json

import pytest

from sb import inherit as I
from sb.common import GROUND_TASKS, T
from sb.render import Call


@pytest.fixture(autouse=True)
def books(monkeypatch):
    monkeypatch.setattr(I.confx, "rules_for", lambda task, book: [f"rule of {I.ALIAS[task]}"])


def row(q, ok, grades, agree=True):
    return {"q": q, "gold": True, "preds": [ok, ok if agree else not ok], "grades": list(grades)}


def test_inherited_rules_come_from_the_two_other_tasks_and_say_so():
    assert I.rules_for(T["a1"], "none") is None and I.rules_for(T["a1"], "own") == ["rule of a1"]
    got = I.rules_for(T["a1"], "inherited")
    assert [r.split(") ")[1] for r in got] == [f"rule of {I.ALIAS[t]}" for t in GROUND_TASKS if t != T["a1"]]
    assert all(r.startswith("(learned in another task: judging whether") for r in got)


def test_one_target_model_per_question_but_every_unit_of_the_small_task():
    us = [{"id": f"{q}{m}", "qid": q, "target_model": m} for q in ("q1", "q2", "q3") for m in ("x", "y", "z")]
    assert len(I.pick(T["a1"], us)) == 9
    assert [u["id"] for u in I.pick(T["a3"], us[::-1])] == ["q1x", "q2y", "q3z"]
    calls = list(range(10))
    assert len(I.chunk_sample(T["a2"], us[0], calls)) == I.CHUNKS and I.chunk_sample(T["a3"], us[0], calls) == calls
    assert I.chunk_sample(T["a2"], us[0], calls) == I.chunk_sample(T["a2"], us[1], calls)       # the same chunks whatever the target model


def test_the_level_that_crosses_the_limit_is_kept_in_part():
    rows = [row("q", True, (10, 10))] * 50 + [row("q", True, (9, 10))] * 18 + [row("q", False, (9, 10))] * 2 + [row("q", True, (5, 5))] * 30
    assert I.needed(I.by_question(rows)) == pytest.approx(1 - (50 + 20 / 2) / 100)       # one wrong label allowed, two at the second level
    assert I.needed(I.by_question(rows), target=.02) == pytest.approx(0)


def test_disagreement_and_missing_answers_always_go_to_an_expert():
    rows = [row("q", True, (10, 10))] * 7 + [row("q", True, (10, 10), agree=False), row("q", True, (10, None)),
                                             {"q": "q", "gold": True, "preds": [None, True], "grades": [None, 9]}]
    assert I.needed(I.by_question(rows)) == pytest.approx(.3)
    assert I.at_least(rows, 10) == (.7, 0) and I.both_at_10(I.by_question(rows)) == pytest.approx(.3)


def test_the_common_threshold_must_hold_in_every_task():
    good, bad = [row("q", True, (8, 8))] * 100, [row("q", False, (8, 8))] * 5 + [row("q", True, (9, 9))] * 95
    assert I.common_threshold({"a1": good}) == 1 and I.common_threshold({"a1": good, "a2": bad}) == 9
    assert I.common_threshold({"a1": [row("q", False, (10, 10))]}) is None


def test_verdict_follows_the_direction():
    def rows(share):                                                    # share of each question's judgments that both labelers keep
        return [row(f"q{q}", True, (10, 10), agree=i < share * 10) for q in range(20) for i in range(10)]
    by = {"none": {a: rows(.4) for a in I.ORDER}, "inherited": {a: rows(.6) for a in I.ORDER}}
    d, lo, hi = I.compare(by, "inherited", "none", n=100)
    assert d == pytest.approx(-.2) and I.verdict(lo, hi) == "fewer expert labels"
    assert I.verdict(*I.compare(by, "none", "inherited", n=100)[1:]) == "more expert labels"
    assert I.verdict(*I.compare(by, "none", "none", n=100)[1:]) == "no difference shown"


def test_the_reported_rule_is_not_moved_by_wrong_labels_below_10():
    clean = [row(f"q{q}", True, (10, 10)) for q in range(10)] + [row(f"q{q}", True, (9, 9)) for q in range(10)]
    wrong = [row(f"q{q}", True, (10, 10)) for q in range(10)] + [row(f"q{q}", False, (9, 9)) for q in range(10)]
    by = {"none": {a: clean for a in I.ORDER}, "own": {a: wrong for a in I.ORDER}}
    assert I.compare(by, "own", "none", n=50, measure=I.both_at_10)[0] == 0 and I.compare(by, "own", "none", n=50)[0] > .4


def unit(q):
    return {"id": q, "qid": q, "target_model": "x", "inputs": {"atomic_facts": {"F1": "one", "F2": "two"}},
            "labels": {T["a2"]: {"Chunk 1": ["F1"]}, T["a1"]: {"S1": "Covered"}, T["a3"]: {"Chunk 1": ["S1"]}}}


def test_labels_then_grades_without_the_notes_of_the_task(monkeypatch):
    monkeypatch.setattr(I.confx, "prompt", lambda c, rules, kind: f"PROMPT {rules}")
    seen = []

    def ask(key, role, messages):
        seen.append((key, role, messages))
        if role == "label":
            return '{"grounded": ["F1", "F2"]}' if key == I.PRIMARY else '{"grounded": ["F1"]}'
        return '{"confidence": {"F1": 10, "F2": 7}}'
    call = Call(T["a2"], "q1", "Chunk 1", "item", {"grounded": "list"})
    got = I.judge_call(ask, call, unit("q1"), ["r"])
    assert got == [{"q": "q1", "gold": True, "preds": [True, True], "grades": [10, 10]}, {"q": "q1", "gold": False, "preds": [True, False], "grades": [7, 7]}]
    grade = seen[1][2]
    assert [m["role"] for m in grade] == ["user", "assistant", "user"] and "none recorded yet" in grade[2]["content"]
    assert "found by checking earlier labels" not in grade[2]["content"] and "[F2] Grounded" in grade[2]["content"]


def test_a_failed_call_leaves_the_judgments_without_a_label(monkeypatch):
    monkeypatch.setattr(I.confx, "prompt", lambda c, rules, kind: "P")

    def ask(key, role, messages):
        raise I.llm.LLMError("HTTP 500")
    got = I.judge_call(ask, Call(T["a1"], "q1", "S1", "item", {"coverage": "x"}), unit("q1"), None)
    assert got == [{"q": "q1", "gold": True, "preds": [None, None], "grades": [None, None]}] and I.level(got[0]) is None


def test_the_run_puts_the_compared_conditions_first_and_keeps_what_is_done_at_the_cap(tmp_path, monkeypatch, capsys):
    order = []

    def collect(cap, task, cond, todo):
        if cond == "own" and task == T["a3"]:
            raise I.debate.CapReached("cap")
        order.append((cond, I.ALIAS[task]))
        return [row(f"q{i}", True, (10, 10), agree=cond != "none") for i in range(5)]
    monkeypatch.setattr(I, "OUT", tmp_path)
    monkeypatch.setattr(I, "load", lambda task: [])
    monkeypatch.setattr(I, "read_jsonl", lambda path: [])
    monkeypatch.setattr(I, "collect", collect)
    I.run(5)
    assert order[:6] == [(c, a) for a in I.ORDER for c in ("none", "inherited")] and order[6:] == [("own", "a1")]
    assert set(json.loads((tmp_path / "inherit.json").read_text())["rows"]["own"]) == {"a1"}
    I.report()
    out = capsys.readouterr().out
    assert "inherited - none: -100.0%" in out and "own - none" not in out
