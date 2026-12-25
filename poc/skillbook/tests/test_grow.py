"""The growth experiment: which items the experts see, one update, and the order of learning and measuring (no API calls)."""
import random

from sb import debate, grow, hfc

S, N, R = hfc.LABELS
KEYS = list(dict.fromkeys((debate.PRIMARY, debate.DEBATER, debate.JUDGE)))


def _rec(i, labels=(S, S, S), grade=9):
    return {"id": f"i{i:02}", "gold": S, "first": {k: {"label": l, "grade": grade, "basis": "no studies", "evidence": ["E1"]}
                                                  for k, l in zip(KEYS, labels)}}


def test_gate_asks_the_least_certain_and_checks_some_kept_labels():
    kept = [_rec(i) for i in range(12)]
    unsure = [_rec(i, grade=7) for i in range(12, 20)]
    split = [_rec(i, labels=(S, N, S), grade=9) for i in range(20, 24)]
    ids = grow.choose_gate(kept + unsure + split, random.Random(0), review=9, audit=3)
    assert len(ids) == len(set(ids)) == 9 and {r["id"] for r in split} <= set(ids)          # disagreement first
    assert len(set(ids) & {r["id"] for r in kept}) == 3 and len(set(ids) & {r["id"] for r in unsure}) == 2


def test_gate_always_fills_the_review_places():
    rs = [_rec(i) for i in range(18)] + [_rec(i, grade=6) for i in range(18, 20)]
    assert len(set(grow.choose_gate(rs, random.Random(0), review=9, audit=3))) == 9
    rs = [_rec(i, grade=6) for i in range(20)]
    assert len(set(grow.choose_gate(rs, random.Random(0), review=9, audit=3))) == 9


def _items(n):
    return [{"id": f"i{i}", "group": f"g{i}", "claim": f"c{i}", "evidence": ["e."], "explanation": "w", "gold": S} for i in range(n)]


def _scripted(scores):
    left, asked = list(scores), []

    def label_all(rules, name):
        k = left.pop(0)
        return [S if i < k else N for i in range(10)]

    def generate(prompt, name):
        asked.append(name)
        return {"edits": [{"op": "add", "text": name, "items": ["1", "C1"]}]}
    return label_all, generate, asked


def test_an_update_is_kept_only_when_it_scores_better():
    old = [{"rid": "R1", "text": "old"}]
    for scores, texts, accepted, asked_for in (((6, 8), ["old", "edit"], "edit", ["edit"]),
                                               ((6, 5, 7), ["old", "edit", "repair"], "repair", ["edit", "repair"]),
                                               ((6, 5, 6), ["old"], None, ["edit", "repair"]), ((10,), ["old"], None, [])):
        label_all, generate, asked = _scripted(scores)
        rules, log = grow.update(old, _items(10), label_all, generate, seed=1)
        assert [r["text"] for r in rules] == texts and log["accepted"] == accepted and asked == asked_for


def test_learning_never_touches_the_holdout_and_both_arms_review_the_same_number():
    assert all(sorted(v) == sorted(debate.ROUNDS) for v in grow.REPEATS.values()) and "holdout" not in debate.ROUNDS

    class Fake:
        used = []

        def routed(self, items, rules, tag):
            return [{**_rec(0), "id": x["id"], "gold": x["gold"]} for x in items]

        def labels(self, items, rules, tag):
            self.used += [x["id"] for x in items]
            return [x["gold"] for x in items]

        def generate(self, tag):
            return None
    parts = {p: [{**x, "id": f"{p}-{x['id']}"} for x in _items(40)] for p in ("seed", *debate.ROUNDS, "holdout")}
    for arm in ("gate", "random"):
        out = grow.run_arm(arm, "a", [], parts, Fake())
        assert [len(v["reviewed"]) for v in out] == [grow.REVIEW] * 5
    assert not any(i.startswith("holdout") for i in Fake.used)


def test_difference_is_paired_and_averages_the_repeats():
    h = {"gold": [S, S], "group": ["g", "g"], "labels": {"v0": [S, N], "a": [S, S], "b": [N, S]}}
    assert [r["d"] for r in grow.differences(h, ["a", "b"], ["v0"])] == [-.5, 1.0]
