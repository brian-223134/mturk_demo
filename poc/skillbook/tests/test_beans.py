"""Check of the first image data set: what is sent to the labelers and how answers are judged (no API calls)."""
import json

from sb import beans as B


def test_the_labeler_gets_the_picture_and_never_the_label():
    files = {c: [f"{c}/{c}_train.{i}.jpg" for i in range(50)] for c in B.LABELS}
    items = B.choose(files)
    assert len(items) == len({x["path"] for x in items}) == 3 * B.PER_LABEL and items == B.choose(files)
    assert [x["gold"] for x in items[:B.PER_LABEL]].count(B.LABELS[0]) < B.PER_LABEL          # mixed, not label by label
    plain, guided = (json.dumps(B.message(b"\xff\xd8pixels", g)) for g in (False, True))
    assert "_train" not in plain + guided and "photo0" not in plain + guided
    assert "pustules" in guided and "pustules" not in plain and "{GUIDE}" not in plain + guided


def test_answers_are_read_and_unknown_labels_count_as_no_answer():
    assert B.parse('{"reason": "small "raised" spots", "label": "Bean Rust"}')["label"] == "bean_rust"
    assert B.parse('{"reason": "r", "label": "halo_blight"}')["label"] is None and B.parse("no idea")["label"] is None


def items(right, mixups):
    return [{"gold": "healthy", "label": "healthy"}] * right + [{"gold": g, "label": a} for (g, a), n in mixups.items() for _ in range(n)]


def test_the_three_criteria():
    rust = ("bean_rust", "angular_leaf_spot")
    good = B.verdict(items(70, {rust: 20, ("healthy", None): 10}))
    assert good == {"right": 0.7, "sees": True, "room": True, "comes back": True}
    assert not B.verdict(items(90, {rust: 10}))["room"] and not B.verdict(items(40, {rust: 60}))["sees"]
    scattered = {(g, a): 2 for g in B.LABELS for a in B.LABELS if g != a}
    assert not B.verdict(items(20, scattered))["comes back"] and not B.verdict(items(10, {}))["comes back"]
