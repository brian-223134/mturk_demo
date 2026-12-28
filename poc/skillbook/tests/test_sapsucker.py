"""Check of the bird calls: which calls are used, what is sent, and how the answers and the five criteria are read (no API calls, no downloads)."""
import json
import random
from collections import Counter

import numpy as np

from sb import sapsucker as P

DATES = [f"201701{d:02}" for d in range(1, 21)]


def boxes():
    return [{"file": f"SSW_{i:03}_{date}_{h}.flac", "from": 10. * n + 5, "to": 10. * n + 6, "low": 2000, "high": 4000, "gold": gold}
            for i, (date, h) in enumerate((d, h) for d in DATES for h in "ab") for gold in random.Random(i).sample(list(P.NAMES.values()), 7) for n in range(3)]


def test_only_clear_calls_near_the_start_are_used():
    row = lambda a, b, s="blujay": {"Filename": "f", "Start Time (s)": str(a), "End Time (s)": str(b), "Low Freq (Hz)": "1", "High Freq (Hz)": "2", "Species eBird Code": s}
    rows = [row(10, 11), row(11.2, 12), row(30, 31), row(31.3, 32, "????"), row(50, 50.2), row(60, 67), row(P.SPAN - 1, P.SPAN + 1), row(80, 81, "mallar3")]
    assert [x["from"] for x in P.calls(rows)] == [10, 11.2]                              # not: overlapped, too short, too long, too late, another species


def test_picking_and_judging_share_no_recording_and_leave_the_held_dates():
    pick, judge = P.choose(boxes(), DATES)
    files = [{x["file"] for x in s} for s in (pick, judge)]
    assert not files[0] & files[1] and (pick, judge) == tuple(P.choose(boxes(), DATES))
    assert {f.split("_")[2] for f in files[0] | files[1]} <= set(DATES[::2])
    for s in (pick, judge):
        assert Counter(x["gold"] for x in s) == dict.fromkeys(P.NAMES.values(), P.PER)
        assert len({(x["file"], x["from"], x["gold"]) for x in s}) == len(s)


def clip(folder, monkeypatch, name="SSW_007_20170101_a.flac", start=5.0):
    monkeypatch.setattr(P, "DATA", folder)
    (folder / "clips").mkdir(exist_ok=True)
    x = {"id": "pick000", "file": name, "from": start, "to": start + 1.5, "low": 1500, "high": 2500, "gold": "Blue Jay"}
    np.save(P.path(x), (3000 * np.sin(2 * np.pi * 1900 * np.arange(int(2.5 * P.RATE)) / P.RATE)).astype("<i2"))
    return x


def test_what_is_sent(tmp_path, monkeypatch):
    x = clip(tmp_path, monkeypatch)
    kinds = lambda given: Counter(p["type"] for p in P.message(x, given, "none")[0]["content"])
    assert kinds("sound") == {"input_audio": 1, "text": 1} and kinds("picture") == {"image_url": 1, "text": 1}
    assert kinds("both") == {"input_audio": 1, "image_url": 1, "text": 1} and kinds("box") == {"text": 1}
    none, guide = (P.message(x, "sound", t, "OLD RULES" if t == "guide" else "")[0]["content"][-1]["text"] for t in P.TEXTS)
    assert "from 0.5 s to 2.0 s of a clip of 2.5 s" in none.replace("goes ", "") and "queedle" not in none and "queedle" in guide and "OLD RULES" in guide
    for given in P.GIVEN:
        text = json.dumps(P.message(x, given, "none")[0]["content"][-1])
        assert text.count("Blue Jay") == 1 and not any(s in text for s in ("SSW", "2017", "pick000", "{BOX}", "{GIVEN}", "{NAMES}", "{MORE}"))
    ask = {"missed": "Blue Jay", "taken": "Ovenbird"}
    pair = P.which(ask, [x, x], "picture")[0]["content"]
    assert Counter(p["type"] for p in pair) == {"text": 3, "image_url": 2} and "teacher" in pair[-1]["text"] and "nasal" not in pair[-1]["text"]
    assert len(P.which(ask, [x, x], "box")[0]["content"]) == 1 and "{" not in pair[-1]["text"].split("# Required")[0]


def test_the_box_is_drawn_around_the_call(monkeypatch):
    seen = []
    monkeypatch.setattr(P.H, "png", seen.append)
    P.H.drawing(np.sin(2 * np.pi * 1900 * np.arange(P.RATE * 2) / P.RATE), P.RATE, low=P.LOW, high=P.HIGH, box=(.5, 1.5, 1500, 2500))
    column, row = seen[0][:512, 450], seen[0][:512, 225:676]                              # halfway through; the box covers the middle half
    edges = [int(np.log(P.HIGH / f) / np.log(P.HIGH / P.LOW) * 512) for f in (2500, 1500)]
    assert all(column[e] == 255 and (row[e] == 255).all() for e in edges) and edges[0] < 256 < edges[1]


def test_a_call_stands_out_from_the_wind():
    t, r = np.arange(2 * P.RATE) / P.RATE, np.random.default_rng(0)
    wind = np.cumsum(r.normal(size=len(t)))                                               # much louder at low pitches
    call = np.where((t > .5) & (t < 1.5), np.sin(2 * np.pi * 3000 * t), 0)
    raw = 9000 * wind / abs(wind).max() + 60 * call
    share = lambda x: (lambda f: f[2 * 3000 - 9:2 * 3000 + 9].sum() / f.sum())(abs(np.fft.rfft(x - x.mean())) ** 2)
    x = P.clear(raw, 1000, 4000)
    f = abs(np.fft.rfft(x)) ** 2
    assert abs(abs(x).max() - 1) < 1e-9 and share(x) > 100 * share(raw)
    assert f[:2 * 700].sum() + f[2 * 5700:].sum() < 1e-9 * f.sum()                         # nothing outside the pitches of the box


def test_reading_the_answers():
    assert P.parse('{"reason": "a "caw" note", "species": "American crow"}') == {"label": "American Crow", "reason": 'a "caw" note'}
    assert P.parse('{"species": "Black capped Chickadee"}')["label"] == "Black-capped Chickadee" and P.parse('{"species": "Mallard"}')["label"] is None
    assert P.parse_clip('{"reason": "clip 1 is flat", "clip": 2}')["label"] == 2 and P.parse_clip("?")["label"] is None


def result(asks, sound=None, box=None):
    names = list(P.NAMES.values())
    items = [{"gold": g, "instrument": f"r{i % 5}"} for g in names for i in range(10)]
    say = lambda wrong: [{"label": names[0] if i % 10 < wrong else x["gold"]} for i, x in enumerate(items)]
    m = P.MAIN
    return {"best": ["picture", "guide"], "judge": {"items": items, "answers": {f"{m}/picture/guide": say(5), f"{m}/picture/guide+unrelated": say(5), f"{m}/box/guide": say(9)}},
            "apart": {"items": asks, "answers": {"picture": sound, "box": box}}}


def test_the_five_criteria():
    t = P.verdict(result([]))
    assert t["apart"] is None and all(t["pass"].values()) and "tells apart" not in t["pass"]            # nothing to ask: left out
    asks = [{"missed": "Ovenbird", "taken": "Blue Jay", "pair": str(i // 2), "gold": i % 2 + 1} for i in range(12)]
    good, first = [{"label": a["gold"]} for a in asks], [{"label": 1}] * 12
    assert P.verdict(result(asks, good, first))["pass"]["tells apart"] and not P.verdict(result(asks, first, first))["pass"]["tells apart"]
    assert not P.verdict(result(asks, good, good))["pass"]["tells apart"]                               # the boxes alone give it away


def test_ear_and_eye_are_compared_on_both_sets():
    items = [{"file": f"r{i % 8}", "gold": "Ovenbird"} for i in range(40)]
    yes, no = [{"label": "Ovenbird"}] * 40, [{"label": None}] * 40
    d = {p: {"items": items, "answers": {"m/sound/none": no if p == "pick" else yes, "m/picture/none": yes}} for p in ("pick", "judge")}
    diff, low, high = P.between(d, "m", "sound", "picture", "none")
    assert diff == .5 and low <= .5 <= high
