"""Growth on audio: what the generator is told, how pairs are dealt, and how the growth run is counted (no API calls)."""
import json
from types import SimpleNamespace

import pytest

from sb import beans_grow as G, speech as P, speech_grow as W

X = {"id": "word000", "utt": "u1", "speaker": "s1", "word": "HAD", "sentence": "HE HAD IT", "nth": [1, 1], "sounds": ["HH", "AE", "D"], "gold": 3, "pair": 0,
     "votes": 4, "heard": "<DEL>"}
OK = {**X, "id": "word001", "utt": "u2", "speaker": "s2", "gold": 0, "votes": 0, "heard": None}


def test_the_experts_marks_are_read_for_the_right_word():
    word = lambda marked, *m: {"text": "HAD", "ref-phones": "HH AE0 D", "phones": marked, "mispronunciations": list(m)}
    details = {"u1": {"words": [word(["HH AE0 D"] * 5), word(["HH AE0 (D)"] * 4 + ["HH AE0 D"])]}}
    heard = {"u1": {"words": [word([]), word([], {"index": 2, "pronounced-phone": "T"})]}}
    assert W.marks({**X, "nth": [2, 2]}, details, heard) == {"votes": 4, "heard": "T"} and W.marks(OK, details, heard)["votes"] == 0


def test_the_generator_reads_every_wrong_answer_and_the_labeler_none_of_the_marks():
    text = W.lesson([], [X, OK], [{"label": 0, "reason": "had"}, {"label": 0, "reason": "had"}], 1)[0]["content"]
    assert "sound 3 (D) is wrong, left out (4 of 5 experts). Agent: nothing is wrong" in text and "Word 2 (agent right)" in text and "u1" not in text
    assert W.lesson([], [OK], [{"label": 0, "reason": ""}], 1) is None
    book, _ = G.apply([], [{"op": "add", "kind": "general", "do": "listen to the end", "words": [1, 2]}, {"op": "add", "kind": "general", "do": "x", "words": [1]}])
    sent = json.dumps(P.message(X, False, b"RIFF", G.view(book, W.KINDS)))
    assert len(book) == 1 and "listen to the end" in sent and "experts" not in sent.replace("work with experts", "") and "left out (4" not in sent
    assert P.message(X, False, b"RIFF", "") == P.message(X, False, b"RIFF")
    looks = P.message(X, False, b"RIFF", "[K1] ends in a stop", W.MEETS)[0]["content"][1]["text"]
    assert "[K1] ends in a stop" in looks and "3 D" in looks and "wrong" not in looks


def test_pairs_stay_together_and_are_learned_once():
    n = len(W.BUILDS) * W.ROUNDS * W.LEARN
    rounds = W.split([{**x, "pair": i, "id": f"{x['id']}-{i}"} for i in range(n) for x in (X, OK)])
    ids = [x["id"] for b in W.BUILDS for r in rounds[b] for x in r]
    assert len(set(ids)) == len(ids) == 2 * n and all(sum(x["gold"] > 0 for x in r) == W.LEARN == len({x["pair"] for x in r}) for b in W.BUILDS for r in rounds[b])
    with pytest.raises(AssertionError):
        W.split([X, OK])


class Fake(W.Agent):
    """Finds the wrong sound only with an entry of this project."""
    def label(self, items, book, tag, guide=False, key=""):
        return [{"label": x["gold"] if any(e["rid"][0] == "K" for e in book) else 0, "reason": ""} for x in items]

    def meets(self, items, book, tag):
        return [["K2"]] * len(items)

    def generate(self, messages, name):
        return [{"op": "add", "kind": "general", "do": "listen to the end", "words": [1, 2]}]


def test_growth_is_counted_against_the_recording_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "OUT", tmp_path)
    ev = [{**x, "id": f"{x['id']}-{i}", "group": f"s{i}"} for i in range(20) for x in (X, OK)]
    start = lambda b: [{"rid": "H1", "kind": "earlier", "when": None, "do": "old", "why": None}]
    G.experiment(Fake(SimpleNamespace(used=lambda: 0.0)), {b: [[X, OK]] * 2 for b in W.BUILDS}, ev, start, W.lesson, "x.json", base="none", steps=(("none", {}), ("guide", {"guide": True})), second="")
    d = json.loads((tmp_path / "x.json").read_text())
    assert G.diff(d, "book", "none") == (.5, .5, .5, 80) and G.diff(d, "book", "earlier")[0] == .5 and G.diff(d, "cumulative", "book")[0] == 0
    assert {"no_edge/a", "second_none", "second_book/b", "round1/a"} <= set(d["answers"]) and [r["right_after"] for r in d["learn"]["book"]["a"]] == [2, 2]


def test_every_question_goes_to_a_model_that_hears(monkeypatch):
    asked = []
    monkeypatch.setattr(W, "MAIN", "listener")
    monkeypatch.setattr(P, "recording", lambda x: b"RIFF")
    monkeypatch.setattr(W.Agent, "each", lambda self, items, tag, message, parse, empty, key="photos", by_item=False: asked.append(key) or [empty] * len(items))
    W.Agent(None).meets([X], [{"rid": "K1", "kind": "edge", "when": "w", "do": "d", "why": None}], "meets/a")
    W.Agent(None).label([X], [], "eval/none", key=W.MAIN)
    assert asked == ["listener", "listener"]
