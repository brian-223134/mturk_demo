"""Label-free principles from the Playbook of another project: what is kept, what is labeled with what, and the verdict (no API calls)."""
import json

import pytest

from sb import cumulate as M, principles as P


def test_principles_that_name_a_label_are_sent_back_once_and_then_dropped():
    prompts, replies = [], [[{"text": "Choose false when the text rejects it."}, {"text": "Check the exact outcome."}],
                            [{"text": "Absence of proof differs from proof of absence."}, {"text": "Keep Not enough  information apart."}]]

    def ask(prompt, n):
        prompts.append(prompt)
        return replies[len(prompts) - 1]
    rules, dropped = P.distill(ask, "INSTR", [{"rid": "R1", "text": "use unproven if"}])
    assert [r["text"] for r in rules] == ["(general, from earlier projects) Absence of proof differs from proof of absence."]
    assert dropped == ["Keep Not enough information apart."] and len(prompts) == 2
    assert "[R1] use unproven if" in prompts[0] and "INSTR" in prompts[0] and "- Choose false when" in prompts[1]


def test_a_clean_answer_is_not_asked_again_and_is_cut_to_the_most():
    asked = []
    rules, dropped = P.distill(lambda p, n: asked.append(n) or [{"text": f"principle {i}"} for i in range(9)], "I", [])
    assert asked == ["1"] and len(rules) == P.MOST and not dropped


@pytest.fixture
def world(tmp_path, monkeypatch):
    item = lambda n, r, i: {"id": f"{n}{r}{i}", "group": f"{n}{r}{i}", "gold": "a", "body": "x"}
    project = lambda n: type("Fake", (), {"name": n, "instr": f"instructions of {n}"})()
    data = {n: (project(n), {r: ([[item(n, r, i) for i in range(3)]], ["never measured"]) for r in M.REPEATS}) for n in P.OTHER}
    book = lambda n: {"rules": [{"rid": "R1", "text": f"rule of {n}", "items": [], "from": [n]}]}
    (tmp_path / "similar.json").write_text(json.dumps({"repeats": {r: {"alone": {n: book(n) for n in P.OTHER}} for r in M.REPEATS}}))
    spent, log = [0.0], []

    def label(self, p, items, rules, tag):
        log.append((p.name, tag, [r["text"] for r in rules], len(items)))
        spent[0] += .1
        return ["a" if rules else "b"] * len(items)
    monkeypatch.setattr(P, "OUT", tmp_path)
    monkeypatch.setattr(P.similar, "load", lambda: data)
    monkeypatch.setattr(P, "read_jsonl", lambda path: [])
    monkeypatch.setattr(P.debate.Cap, "used", lambda self: spent[0])
    monkeypatch.setattr(P.PrincipleCalls, "label", label)
    monkeypatch.setattr(P.PrincipleCalls, "principles", lambda self, source, rep: lambda prompt, n: [{"text": f"principle of {source} {rep}"}])
    return log, lambda: json.loads((tmp_path / "principles.json").read_text())


def test_each_project_is_labeled_with_the_principles_of_the_other(world):
    log, saved = world
    P.run(5)
    used = {(name, tag): rules for name, tag, rules, _ in log}
    assert used["healthfc", "principles/a"] == ["(general, from earlier projects) principle of pubhealth a"]
    assert used["pubhealth", "principles/b"] == ["(general, from earlier projects) principle of healthfc b"]
    assert "rule of pubhealth" in used["healthfc", "rules/a"][0] and used["healthfc", "none"] == []
    assert {n for *_, n in log} == {6}                       # the learning items of both repeats
    ps = P.pairs(saved(), "principles")
    assert len(ps) == 4 and M.mean_of(ps) == 1 and M.mean_of(P.pairs(saved(), "principles", "rules")) == 0


def test_the_reference_is_left_out_when_the_cap_is_near(world):
    log, saved = world
    P.run(1.2)                                               # 0.6 spent, 0.6 left, the reference would need more
    assert saved()["rules"] == {} and not any(tag.startswith("rules") for _, tag, *_ in log)


def test_verdict():
    assert [P.verdict(*v) for v in ((.01, .02), (-.02, -.01), (-.01, .01))] == ["starts better", "starts worse", "no difference shown"]
