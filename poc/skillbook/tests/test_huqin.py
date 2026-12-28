"""Check of the huqin clips: which clips are used, what is sent, and how the input and the four criteria are read (no API calls, no downloads)."""
import http.client
import json
import struct
from collections import Counter

import numpy as np

from sb import huqin as H


def names():
    return {f"{i}/{t}/1_{n}" for i in (*H.INSTRUMENTS, "Zhuihu") for t in (*H.NAMES, "JiG") for n in range(30) if (i, t) != ("Gaohu", "TiaoG")}


def test_picking_and_judging_use_different_clips():
    pick, judge = H.choose(names())
    assert not {x["name"] for x in pick} & {x["name"] for x in judge} and (pick, judge) == tuple(H.choose(names()))
    for s in (pick, judge):
        assert Counter(x["gold"] for x in s) == dict.fromkeys(H.NAMES, H.PER)
        assert {x["instrument"] for x in s} == set(H.INSTRUMENTS)                      # the other players stay unused
        assert min(Counter(x["instrument"] for x in s if x["gold"] == "TiaoG").values()) >= 2


def wav(x, rate=48000):
    data = (x * 2 ** 31).astype("<i4").tobytes()
    return b"RIFF" + struct.pack("<I", 0) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, 4 * rate, 4, 32) + b"data" + struct.pack("<I", len(data)) + data


def test_what_is_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "DATA", tmp_path)
    (tmp_path / "clips").mkdir()
    x = {"id": "pick000", "name": "Erhu-1/Trill/1_1_9_1", "instrument": "Erhu-1", "gold": "Trill"}
    tone = .01 * np.sin(2 * np.pi * 440 * np.arange(24000) / 48000)
    H.path(x, ".wav").write_bytes(wav(tone))
    for k in range(H.FRAMES):
        H.path(x, f"_{k}.jpg").write_bytes(b"\xff\xd8")
    kinds = lambda given: Counter(p["type"] for p in H.message(x, given, "none")[0]["content"])
    assert kinds("sound") == {"input_audio": 1, "text": 1} and kinds("picture") == {"image_url": 1, "text": 1} and kinds("frames") == {"input_audio": 1, "image_url": H.FRAMES, "text": 1}
    assert kinds("length") == {"text": 1}
    none, guide = (H.message(x, "sound", t, "OLD RULES" if t == "guide" else "")[0]["content"][-1]["text"] for t in H.TEXTS)
    assert "0.50 s" in none and "martel" not in none and "martel" in guide and "OLD RULES" in guide and "OLD RULES" not in none
    for given in H.GIVEN:
        text = json.dumps(H.message(x, given, "guide")[0]["content"][-1])
        assert not any(s in text for s in ("1_1_9_1", "Erhu", "pick000", "{SECONDS}", "{GIVEN}", "{FRAMES}", "{MORE}"))
    got, rate = H.samples(wav(tone))
    assert rate == 48000 and abs(abs(got).max() - 1) < 1e-9 and len(H.sound(got, rate)) == 44 + 2 * (24000 + 2 * int(H.QUIET * 48000))


def test_the_picture_shows_the_pitch_where_it_should_be(monkeypatch):
    seen = []
    monkeypatch.setattr(H, "png", seen.append)
    H.drawing(np.sin(2 * np.pi * 1200 * np.arange(48000) / 48000), 48000)               # 1200 Hz is halfway between 150 and 9600 on the logarithmic scale
    assert abs(int(seen[0][:512, 450].argmax()) - 256) <= 2 and (seen[0][-1] == 255).sum() == 20       # marks for 1 s


def test_reading_the_answers():
    assert H.parse('{"reason": "a "short" note", "technique": "port"}') == {"label": "Port", "reason": 'a "short" note'}
    assert H.parse('{"technique": "Trill (颤音)"}')["label"] == "Trill" and H.parse('{"technique": "Legato"}')["label"] is None and H.parse("?")["label"] is None


def items():
    return [{"gold": t, "instrument": H.INSTRUMENTS[i % 5]} for t in H.NAMES for i in range(10)]


def say(wrong, other="Port"):
    """The first `wrong` clips of every technique but `other` are taken for it."""
    return [{"label": other if x["gold"] != other and i % 10 < wrong else x["gold"]} for i, x in enumerate(items())]


def test_the_input_is_chosen_by_right_answers_and_a_tie_goes_to_the_simpler_one():
    got = {f"{H.MAIN}/{i}/{t}": say(5) for i in H.INPUTS for t in H.TEXTS}
    assert H.best(items(), got) == ("sound", "none")
    got[f"{H.MAIN}/picture/guide"] = say(4)
    assert H.best(items(), got) == ("picture", "guide")


def test_the_four_criteria():
    passes = lambda plain, unrelated=None, length=say(9), what=items(): H.verdict(what, plain, unrelated or plain, length)["pass"]
    t = H.verdict(items(), say(5), say(5), say(9))
    assert t["right"] == .55 and (t["wrong"], t["back"]) == (45, 45) and all(t["pass"].values())
    assert not passes(say(5), say(6))["bears text"] and not passes(say(2))["comes back"] and not passes(say(1))["room"]
    assert not passes(say(9))["sees"] and not passes(say(5), length=say(5))["sees"]                  # no better than from the length alone
    assert not passes(say(5), what=[{**x, "instrument": "Gaohu"} for x in items()])["comes back"]


def test_a_connection_that_drops_half_way_is_tried_again(monkeypatch):
    class Answer:
        headers, reads = {"content-range": "bytes 0-1/9"}, 0
        __enter__, __exit__ = lambda self: self, lambda self, *a: None

        def read(self):
            Answer.reads += 1
            if Answer.reads < 3:
                raise http.client.IncompleteRead(b"x")
            return b"ok"
    monkeypatch.setattr(H.urllib.request, "urlopen", lambda *a, **k: Answer())
    monkeypatch.setattr(H.time, "sleep", lambda s: None)
    assert H.fetch("https://example.org/a.zip", 0, 1) == (b"ok", 9) and Answer.reads == 3


def test_often_confused_techniques_are_played_side_by_side_in_both_orders():
    clips = [{"id": f"{i}{t}{n}", "instrument": i, "gold": t} for i in ("Erhu-1", "Gaohu") for t in ("Trill", "Vibrato", "Port") for n in range(4)]
    seconds = {x["id"]: 1 + n / 10 for n, x in enumerate(clips)}
    asks = H.pairs(clips, {("Trill", "Vibrato"): H.OFTEN, ("Port", "Vibrato"): H.OFTEN - 1}, seconds)
    where = {x["id"]: x for x in clips}
    assert len(asks) == 16 and {(a["missed"], a["taken"]) for a in asks} == {("Trill", "Vibrato")}
    assert all(where[a["clips"][a["gold"] - 1]]["gold"] == "Trill" and len({where[c]["instrument"] for c in a["clips"]}) == 1 for a in asks)
    assert Counter(c for a in asks for c in a["clips"]) == dict.fromkeys((x["id"] for x in clips if x["gold"] != "Port"), 2)
    wave = (np.sin(np.arange(4800) / 9), 48000)
    both, control = (H.which(asks[0], w)[0]["content"] for w in ([wave, wave], [.5, 1.25]))
    assert Counter(p["type"] for p in both) == {"text": 3, "input_audio": 2} and len(control) == 1 and "0.50 s" in control[0]["text"] and "1.25 s" in control[0]["text"]
    assert "resiliently" in both[-1]["text"] and "periodic" in both[-1]["text"] and "Easily" not in both[-1]["text"] and "{" not in both[-1]["text"].split("# Required")[0]
    all_right, first = [{"label": a["gold"]} for a in asks], [{"label": 1}] * 16
    assert "portamento" not in both[-1]["text"] and H.hears(asks, all_right, first)["enough"]
    t = H.hears(asks, first, first)
    assert t["right"] == t["low"] == .5 and not t["heard"] and not t["enough"]           # always the first clip: no more than guessing
    t = H.hears(asks, all_right, all_right)
    assert not t["used"] and not t["enough"]                                             # the length alone gives it away
