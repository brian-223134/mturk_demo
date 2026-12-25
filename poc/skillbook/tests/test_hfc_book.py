"""Building the HealthFC Playbook and comparing with / without it (scripted models, no API calls)."""
from sb import hfc, hfc_book as hb

S, N, R = hfc.LABELS


def _items(n=12):
    return [{"id": f"i{i}", "group": f"g{i // 2}", "claim": f"claim {i}", "evidence": [f"fact {i}."], "explanation": f"WHY{i}",
             "gold": S if i % 3 else R} for i in range(n)]


def _models(items, scores):
    """scores: how many labels are right in each labeling round, in order."""
    prompts, seen, left = [], [], list(scores)

    def label_all(rules, name):
        seen.append((name, [r["rid"] for r in rules]))
        k = left.pop(0)
        return [x["gold"] if i < k else N for i, x in enumerate(items)]

    def generate(prompt, name):
        prompts.append((name, prompt))
        return {"edits": [{"op": "add", "text": f"rule {name}", "items": ["1", "C1"]}]}
    return label_all, generate, prompts, seen


def test_accepted_rules_are_kept_and_the_next_round_builds_on_them():
    items = _items()
    label_all, generate, prompts, seen = _models(items, [6, 8, 10])
    b = hb.build(items, label_all, generate, say=lambda *_: None)
    assert [r["text"] for r in b["rules"]] == ["rule 1", "rule 2"] and b["accepted"] and b["final_round"] == "2"
    assert "[R1] rule 1" in prompts[1][1] and seen == [("0", []), ("1", ["R1"]), ("2", ["R1", "R2"])]


def test_a_worse_playbook_is_repaired_and_then_dropped():
    items = _items()
    label_all, generate, prompts, _ = _models(items, [6, 4, 5, 9])
    b = hb.build(items, label_all, generate, say=lambda *_: None)
    assert [n for n, _ in prompts] == ["1", "1fix", "2"] and [r["text"] for r in b["rules"]] == ["rule 2"]
    assert "label before" in prompts[1][1] and '"rule 1"' in prompts[2][1].split("# Rejected edits")[1]


def test_without_any_accepted_round_the_result_says_so():
    items = _items()
    label_all, generate, _, _ = _models(items, [8, 5, 7, 4, 6])
    b = hb.build(items, label_all, generate, say=lambda *_: None)
    assert not b["accepted"] and b["final_round"] == "1fix" and b["learn_score_without"] == 8 / 12


def test_the_generator_reads_the_explanations_and_learning_and_test_items_do_not_overlap():
    items = _items()
    label_all, generate, prompts, _ = _models(items, [6, 8, 10])
    hb.build(items, label_all, generate, say=lambda *_: None)
    assert "expert explanation: WHY0" in prompts[0][1] and "WHY" not in hfc.label_prompt(items[0], [{"rid": "R1", "text": "t"}])
    assert not set(hb.LEARN) & set(hb.TEST) and "holdout" not in hb.LEARN + hb.TEST


def test_gain_counts_fixed_and_broken_items_of_the_same_id():
    def rec(i, label):
        return {"id": i, "gold": S, "group": i, "part": "r3", "first": {"m": {"label": label}}}
    ps = hb.paired([rec("a", N), rec("b", S), rec("c", S)], [rec("c", S), rec("a", S), rec("b", None)], "m")
    assert {r["id"]: r["gain"] for r in ps} == {"a": 1, "b": -1, "c": 0}


def test_a_build_without_explanations_shows_none_in_any_prompt():
    items = _items()
    label_all, generate, prompts, _ = _models(items, [6, 4, 5, 9])
    hb.build(items, label_all, generate, say=lambda *_: None, explain=False)
    assert [n for n, _ in prompts] == ["1", "1fix", "2"]
    assert all("WHY" not in p and "explanation" not in p.lower() for _, p in prompts) and "expert label" in prompts[0][1]


def test_explained_compares_the_same_items():
    rec = lambda i, l: {"id": i, "gold": S, "group": i, "first": {hb.PRIMARY: {"label": l}}}
    rows = hb.explained([rec("a", N), rec("b", S), rec("c", N)], [rec("b", S), rec("a", S)], [{"a": S, "b": N}, {"a": N, "b": S}])
    assert [(r["with"], r["each"], r["diff"]) for r in rows] == [(0, [-1, 0], .5), (1, [1, 0], .5)]
