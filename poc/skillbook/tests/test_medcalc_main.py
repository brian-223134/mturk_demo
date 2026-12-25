"""Main experiment on clinical calculations: which items are used, the order of the run and the three answers (no API calls)."""
import json

from sb import medcalc as K, medcalc_main as B

EDGE = " The patient's weight is 120 lbs so this converts to 54 kg."


def item(calc, i, edge=False, typo=False, group=None):
    return {"id": f"{calc}{i}", "calc": calc, "group": group or f"{calc}{i}", "note": f"note {calc}{i}", "question": "q", "gold": "10", "low": "9.5", "high": "10.5",
            "solution": f"The patient's weight is {40 + i} kg." + (EDGE if edge else ""), "edge": edge, "typo": typo, "score": calc == "A"}


def test_learning_items_are_new_and_the_exceptions_that_come_back_are_held_out():
    train = {c: [item(c, i, edge=c == "A" and i % 12 == 0, typo=i == 1) for i in range(240)] for c in "AN"}
    test = {c: [item(c, 1000 + i, edge=i == 0, group=f"{c}{i + 2}" if i < 3 else None) for i in range(20)] for c in "AN"}   # three notes also in train
    d = B.choose(train, test, ["A", "N"], avoid={"A12", "N5"})
    learned = {b: [x for r in d["rounds"][b] for x in r] for b in "ab"}
    groups = {b: {x["group"] for x in learned[b]} for b in "ab"}
    taken = groups["a"] | groups["b"]
    assert [len(r) for r in d["rounds"]["a"]] == [4] * 5 and len(taken) == 40 and not taken & {"A12", "N5", "A1", "N1", "A2", "A3", "A4", "N2"}
    assert all(sum(x["edge"] for x in r) == 1 for b in "ab" for r in d["rounds"][b])                        # only A has edge items
    for b in "ab":
        back = d["back"][b]
        assert back and all(x["calc"] == "A" and x["edge"] for x in back) and not {x["group"] for x in back} & (taken | {"A12", "A1"})
    assert len(d["test"]) == 40 and [x["id"] for x in d["test"] if x["edge"]] == ["A1000", "N1000"]         # rare by the counts of the train file


def test_the_run_answers_the_three_questions_and_leaves_extras_for_last(tmp_path, monkeypatch, capsys):
    test, back = [item("A", i) for i in range(4)] + [item("N", i) for i in range(4)], [item("A", i, edge=True) for i in range(10, 14)]
    order = []

    def answer(self, items, fmt="none", book=(), tag="", with_spec=False):
        order.append(tag)
        if tag.startswith("test/round1"):
            raise K.debate.CapReached("cap")
        kinds = {e["kind"] for e in book}
        good = lambda x: "edge" in kinds if x["edge"] else with_spec or bool(kinds)
        return [{"steps": "s", "answer": 10 if good(x) else 0} for x in items]
    edits = [{"op": "add", "kind": "calculator", "calculator": "A", "do": "d", "items": [1]}, {"op": "add", "kind": "edge", "calculator": "A", "when": "w", "do": "d", "items": [1]}]
    monkeypatch.setattr(B, "OUT", tmp_path)
    monkeypatch.setattr(B, "read_jsonl", lambda path: [])
    monkeypatch.setattr(B, "prepare", lambda: ({"learned": ["A", "N"], "test": test, "rounds": {b: [[item("A", 20), item("A", 21)]] * 5 for b in "ab"},
                                                "back": {b: back for b in "ab"}}, {}))
    monkeypatch.setattr(K.Agent, "answer", answer)
    monkeypatch.setattr(K.Agent, "generate", lambda self, text, name: {"edits": edits})
    B.run(4.5)
    assert [t for t in order if not t.startswith("learn/")] == ["test/none", "test/spec"] + [f"{w}/{n}/{b}" for w, n in (
        ("test", "book"), ("test", "spec_book"), ("back", "none"), ("back", "book"), ("back", "no_edge"), ("test", "no_edge")) for b in "ab"] + ["test/round1/a"]
    B.report()
    out = capsys.readouterr().out
    assert "stopped: cap" in out
    assert "knowledge builds up: book - none on test +100.0% (+100.0% to +100.0%) -> yes" in out
    assert "edge cases help when they come back: book - no_edge on back +100.0% (+100.0% to +100.0%) -> yes" in out
    assert "more than the published calculator: spec_book - spec on test +0.0% (+0.0% to +0.0%) -> not shown" in out
    assert json.loads((tmp_path / "medcalc_main.json").read_text())["learn"]["a"][-1]["book"]


def test_builds_count_equally_and_edge_entries_can_be_taken_out():
    x, ok, no = item("A", 1), {"answer": 10}, {"answer": 0}
    result = {"test": [], "back": {"a": [x] * 4, "b": [x]}, "answers": {"back/book/a": [ok] * 4, "back/book/b": [no], "back/none/a": [no] * 4, "back/none/b": [no]}}
    assert B.diff(result, "back", "book", "none", lambda x, b: True) == (0.5, 0.5, 0.5) and B.score(result, "back", "book", lambda x, b: True) == 0.5
    book = [{"kind": "general", "calculator": None, "do": "g"}, {"kind": "edge", "calculator": "A", "when": "w", "do": "e"}]
    assert K.view("cases", B.without_edge(book), "A") == "## General\n- g" and K.view("cases", B.without_edge(book), "B") == K.view("cases", book, "B")
