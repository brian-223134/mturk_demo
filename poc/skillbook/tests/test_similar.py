"""Carrying a Playbook between two projects of the same kind: what runs in which order, and the fixed verdict (no API calls)."""
import json

import pytest

from sb import cumulate as M, similar as S


def _item(n, i):
    return {"id": f"{n}{i}", "group": f"{n}{i}", "gold": "a", "body": "x"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """HealthFC's per-project runs come from the earlier file; stages are replaced by a record of what they were given."""
    names = ("healthfc", "pubhealth")
    data = {n: (n, {r: ([], [_item(n, i) for i in range(4)]) for r in M.REPEATS}) for n in names}
    rule = lambda n: {"rid": "R1", "text": f"rule of {n}", "items": [], "from": [n]}
    made = lambda n, start: {"rules": [*start, rule(n)], "curve": [["a"] * 4] * 4, "log": []}
    old = {"items": {"healthfc": {r: data["healthfc"][1][r][1] for r in M.REPEATS}}, "repeats": {r: {"alone": {"healthfc": made("healthfc", [])}} for r in M.REPEATS}}
    (tmp_path / "cumulate.json").write_text(json.dumps(old))
    spent, log = [0.0], []

    def stage(calls, data, rep, name, start, tag):
        log.append((rep, name, [r["text"] for r in start]))
        spent[0] += .5
        return made(name, start)
    monkeypatch.setattr(S, "OUT", tmp_path)
    monkeypatch.setattr(S, "load", lambda: data)
    monkeypatch.setattr(S, "read_jsonl", lambda path: [])
    monkeypatch.setattr(S, "stage", stage)
    monkeypatch.setattr(S.debate.Cap, "used", lambda self: spent[0])
    monkeypatch.setattr(S.SimilarCalls, "label", lambda self, p, items, rules, tag: ["b"] * len(items))
    return log, lambda: json.loads((tmp_path / "similar.json").read_text())


def test_the_main_direction_runs_first_and_the_second_only_while_the_cap_allows(world):
    log, saved = world
    S.run(2.9)                                               # 4 stages at 0.5 leave 0.9: one more stage, then 0.4 is too little
    assert sorted(log[:2]) == [("a", "pubhealth", []), ("b", "pubhealth", [])]
    assert sorted(log[2:4]) == [("a", "healthfc", ["rule of pubhealth"]), ("b", "healthfc", ["rule of pubhealth"])]
    assert log[4:] == [("a", "pubhealth", ["rule of healthfc"])]
    r = saved()["repeats"]
    assert set(r["a"]["orders"]) == {"pubhealth-healthfc", "healthfc-pubhealth"} and set(r["b"]["orders"]) == {"pubhealth-healthfc"}


def test_saved_runs_fit_the_comparisons_of_the_main_experiment(world):
    _, saved = world
    S.run(10)
    c, back = M.comparisons(saved()), M.retention(saved())
    assert [p["project"] for p in c["end"]] == ["healthfc", "pubhealth"] * 2 and M.mean_of(c["end"]) == 0
    assert len(back) == 4 and M.mean_of(back) == -1          # the first project, measured again, lost everything


def test_verdict_needs_one_clear_side_and_no_clear_opposite():
    up, down, none = (.01, .05), (-.05, -.01), (-.01, .02)
    assert [S.verdict(*v) for v in ((up, none), (none, up), (down, none), (none, none), (up, down))] == \
        ["helps", "helps", "hurts", "no difference shown", "no difference shown"]


def test_pubhealth_measures_items_that_screening_did_not_touch(monkeypatch):
    monkeypatch.setattr(S.screen.PubHealth, "load", lambda self: [_item("p", i) for i in range(900)])
    monkeypatch.setattr(M, "load", lambda: {"healthfc": None})
    _, reps = S.load()["pubhealth"]
    used = {x["id"] for part in S.screen.take(S.screen.PubHealth().load(), (S.screen.LEARN, S.screen.TEST)) for x in part}
    (a, test), (b, same) = reps["a"], reps["b"]
    learned = [x["id"] for c in a + b for x in c]
    assert test == same and len(test) == M.MEASURE and not used & {x["id"] for x in test}
    assert len(learned) == len(set(learned)) == 2 * M.ROUNDS * M.REVIEW and set(learned) <= used
