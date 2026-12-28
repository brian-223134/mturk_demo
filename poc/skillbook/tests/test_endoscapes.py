"""Check of the surgical frames: which frames are compared, what is sent, and the four criteria (no API calls)."""
import json

from sb import endoscapes as E


def test_only_judgments_that_all_three_share_are_used():
    row = {"cvs_annotator_1": "[1, 0, 1]", "cvs_annotator_2": "[1, 0, 0]", "cvs_annotator_3": "[1.0, 0.0, 1]"}
    assert E.shared(row) == [True, False, None]


def rows(videos=6):
    return [{"vid": str(v), "frame": f, "shared": [f >= 5000, None, False]} for v in range(videos) for f in range(1000, 9000, 125)]


def test_a_met_frame_is_paired_with_the_nearest_one_of_its_video():
    items = E.pairs(rows(), pairs_per=8)
    by = {}
    for x in items:
        by.setdefault(x["pair"], {})[x["gold"]] = x
    assert len(by) == 8 and {x["criterion"] for x in items} == {1} and len({x["vid"] for x in items}) == 6      # every video before any twice
    assert len({(x["vid"], x["frame"]) for x in items}) == 16 and items == E.pairs(rows(), pairs_per=8)
    for p in by.values():
        assert p["yes"]["vid"] == p["no"]["vid"] and p["yes"]["frame"] >= 5000 > p["no"]["frame"] and p["yes"]["frame"] - p["no"]["frame"] >= E.APART


def test_the_labeler_gets_the_checklist_of_its_criterion_only():
    x = {"id": "frame000", "criterion": 3, "vid": "17", "frame": 4321, "gold": "yes", "pair": "3-0"}
    none, guide, more = (json.dumps(E.message(x, b"\xff\xd8", c, "OLD RULES")) for c in ("none", "guide", "unrelated"))
    assert "hanging" not in none and "hanging" in guide and "tubular" not in guide and "OLD RULES" in more and "OLD RULES" not in guide
    assert not any(s in more for s in ("4321", "frame000", "{GUIDE}", "{NAME}"))
    assert E.parse('{"reason": "a "clear" view", "met": "No"}') == {"label": "no", "reason": 'a "clear" view'} and E.parse("?")["label"] is None


def test_the_four_criteria():
    items = [{"criterion": 1, "gold": g, "vid": str(i % 5)} for i in range(50) for g in ("yes", "no")]
    say = lambda wrong: [{"label": "no" if x["gold"] == "yes" and i < 2 * wrong else x["gold"]} for i, x in enumerate(items)]
    t = E.verdict(items, say(30), say(35))
    assert t["right"] == .7 and (t["wrong"], t["back"]) == (30, 30) and all(t["pass"].values())
    assert not E.verdict(items, say(30), say(36))["pass"]["bears text"] and not E.verdict(items, say(10), say(10))["pass"]["room"]
    one = [{**x, "vid": "1"} for x in items]
    assert not E.verdict(one, say(30), say(30))["pass"]["comes back"] and not E.verdict(items, say(45), say(45))["pass"]["sees"]


def test_both_frames_of_a_pair_are_shown_in_both_orders():
    asks = E.both_orders(E.pairs(rows(), pairs_per=8))
    assert len(asks) == 16 and [a["gold"] for a in asks[:2]] == [1, 2] and asks[0]["frames"] == asks[1]["frames"][::-1]
    text = json.dumps(E.which(asks[0], b"a", b"b"))
    assert text.count('"image_url": {') == 2 and "tubular" in text and str(asks[0]["frames"][0]) not in text
    share, lo, hi = E.picks(asks, [{"label": 1}] * 16)             # always the first frame: no more than guessing
    assert share == lo == hi == .5 and E.picks(asks, [{"label": a["gold"]} for a in asks])[0] == 1
