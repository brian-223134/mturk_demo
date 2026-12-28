"""Growth on photos: how photos are split, how the Playbook changes, and how the comparisons are counted (no API calls)."""
import json

from sb import beans as B, beans_grow as G


def files():
    return {part: {c: [f"{part}/{c}/{c}_{part}.{i}.jpg" for i in range(n)] for c in B.LABELS} for part, n in (("train", 200), ("validation", 5), ("test", 4))}


def test_no_photo_is_learned_twice_or_measured_after_learning():
    avoid = [f"train/{c}/{c}_train.{i}.jpg" for c in B.LABELS for i in range(30)]
    d = G.choose(files(), avoid)
    learned = [x["path"] for b in G.BUILDS for r in d["rounds"][b] for x in r]
    assert len(learned) == len(set(learned)) == len(G.BUILDS) * G.ROUNDS * G.REVIEW and not set(learned) & set(avoid)
    assert all(p.startswith("train/") for p in learned) and len(d["eval"]) == 27 and not any(x["path"].startswith("train/") for x in d["eval"])
    assert all(sum(x["gold"] == c for x in r) == G.REVIEW // 3 for b in G.BUILDS for r in d["rounds"][b] for c in B.LABELS)
    assert d == G.choose(files(), avoid)


EDGE = {"op": "add", "kind": "edge", "when": "one torn spot", "do": "healthy", "photos": [1]}


def test_edits_keep_the_earlier_project_and_need_support():
    start = [{"rid": "H1", "kind": "earlier", "when": None, "do": "old rule", "why": None}]
    book, notes = G.apply(start, [{"op": "add", "kind": "general", "do": "shape first", "photos": [1, 2]}, {"op": "add", "kind": "general", "do": "x", "photos": [1]},
                                  EDGE, {**EDGE, "when": None}, {"op": "remove", "id": "H1"}])
    assert [(e["rid"], e["kind"]) for e in book] == [("H1", "earlier"), ("K1", "general"), ("K2", "edge")] and len(notes) == 3
    text = G.view(book)
    assert text.index("old rule") < text.index("shape first") < text.index("When one torn spot: healthy") and G.view([]) == ""
    assert "torn" not in G.view(G.without_edge(book))
    book, _ = G.apply(book, [{"op": "remove", "id": "K1"}, {"op": "revise", "id": "K2", "when": "two torn spots", "do": "healthy"}])
    assert [e["rid"] for e in book] == ["H1", "K2"] and book[1]["when"] == "two torn spots" and start[0]["do"] == "old rule"


def test_a_round_that_makes_labels_worse_is_dropped():
    rounds = [[{"path": f"train/{r}{i}", "gold": "healthy"} for i in range(4)] for r in range(2)]
    prompts = []

    def label(items, book, name):                     # the first entry helps, the second one hurts
        right = {0: 2, 1: 4 if name.endswith("1after") else 3, 2: 0}[len(book)]
        return [{"label": "healthy" if i < right else "bean_rust", "reason": "r"} for i in range(len(items))]

    def generate(messages, name):
        prompts.append(messages)
        return [EDGE]
    log = G.learn([], rounds, label, generate, lambda k, xs, got, n: G.lesson(k, xs, got, lambda x: b"pixels", n), "book/a", say=lambda s: None)
    assert [r["kept"] for r in log] == [True, False] and len(log[-1]["book"]) == 1 and len(log[-1]["tried"]) == 2
    texts = [p["text"] for p in prompts[0][0]["content"] if p["type"] == "text"]
    assert sum("WRONG" in t for t in texts[1:]) == 2 and sum("(right)" in t for t in texts[1:]) == G.GOOD and "train/" not in json.dumps(prompts)


def test_edge_question_counts_only_photos_that_meet_a_condition():
    ev = [{"id": f"e{i}", "gold": "healthy", "part": "test"} for i in range(40)]
    yes, no = {"label": "healthy"}, {"label": "bean_rust"}
    result = {"eval": ev, "meets": {b: [["K1"]] * 20 + [[]] * 20 for b in G.BUILDS},
              "answers": {"guide": [no] * 40, **{f"book/{b}": [yes] * 20 + [no] * 20 for b in G.BUILDS}, **{f"no_edge/{b}": [no] * 40 for b in G.BUILDS}}}
    met = lambda i, x, b: bool(result["meets"][b][i])
    assert G.diff(result, "book", "no_edge", met) == (1, 1, 1, 40) and G.diff(result, "book", "guide")[0] == 0.5
    assert G.diff(result, "book", "no_edge", lambda i, x, b: False) is None
    assert [G.verdict(.1, .2, 40, True), G.verdict(.1, .2, 5, True), G.verdict(-.2, -.1, 99), G.verdict(-.1, .1, 99)] == ["yes", "too few photos", "it hurts", "not shown"]
    assert G.parse_meets('{"meets": ["K2", "K9"]}', ["K1", "K2"]) == ["K2"] and G.parse_meets("none", ["K1"]) == []
