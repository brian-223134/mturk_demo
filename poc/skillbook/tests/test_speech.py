"""Check of the first audio data set: items made from the experts' marks, what is sent, and how answers are judged (no API calls)."""
import json

from sb import speech as P


def word(text, ref, marks):
    return {"text": text, "ref-phones": ref, "phones": marks}


def test_expert_marks_become_votes_per_sound():
    v, inserted = P.votes(word("BEAR", "B EH0 R", ["B (EH0) (R)", "B {EH0} {R}", "B EH0 R", "B (EH0 R)", "B EH0 [L] R"]))
    assert v == [0, 2, 2] and inserted == 1


def corpus():
    clean, final = ["HH AE0 D"] * 5, ["HH AE0 (D)"] * 4 + ["HH AE0 D"]
    details = {"u1": {"words": [word("HAD", "HH AE0 D", final), word("HAD", "HH AE0 D", clean)]}, "u2": {"words": [word("HAD", "HH AE0 D", clean)]},
               "u3": {"words": [word("HAD", "HH AE0 D", ["HH AE0 (D)"] * 3 + ["HH AE0 D"] * 2)]}}
    return P.words(details, ["u1", "u2", "u3"], {"u1": "s1", "u2": "s2", "u3": "s3"})


def test_a_wrong_word_is_paired_with_the_same_word_of_another_speaker():
    wrong, right = corpus()
    assert [(x["utt"], x["gold"], x["nth"]) for x in wrong] == [("u1", 3, [1, 2])] and len(right["HAD"]) == 2       # three of five experts: neither
    items = P.choose(wrong, right)
    assert sorted((x["utt"], x["gold"]) for x in items) == [("u1", 3), ("u2", 0)] and len({x["pair"] for x in items}) == 1
    assert P.choose(wrong, right, without={"u1"}) == []                                      # a recording used before is not used again


def test_the_labeler_gets_the_recording_and_no_answer():
    x = P.choose(*corpus())[0]
    text = json.dumps(P.message(x, True, b"RIFF"))
    assert "input_audio" in text and "schwa" in text and "1 HH, 2 AE, 3 D" in text and x["utt"] not in text and "gold" not in text and "{" + "GUIDE}" not in text
    blind = json.dumps(P.message(x, False))
    assert "input_audio" not in blind and "schwa" not in blind and "missing" in blind
    assert P.parse('{"heard": "had "hat"", "wrong": 3}', x) == {"wrong": 3, "heard": 'had "hat"'} and P.parse('{"wrong": 9}', x)["wrong"] is None


def test_the_three_criteria():
    x, y = {"sounds": ["HH", "AE", "D"], "gold": 3}, {"sounds": ["HH", "AE", "D"], "gold": 0}
    t = P.verdict([x] * 10 + [y] * 10, [{"wrong": 3}] * 5 + [{"wrong": 2}] * 3 + [{"wrong": 0}] * 2 + [{"wrong": 0}] * 7 + [{"wrong": 1}] * 3)
    assert t["hears"] == .75 and t["right"] == .6 and t["about"] == {"D": 5, "HH": 3} and all(t["pass"].values())
    none = P.verdict([x] * 10 + [y] * 10, [{"wrong": 0}] * 20)
    assert none["hears"] == .5 and not none["pass"]["hears"]
