"""Growth on playing techniques: how clips are dealt, what the generator and the labeler read, and what is counted (no API calls, no downloads)."""
import json
from collections import Counter
from types import SimpleNamespace

import numpy as np

from sb import beans_grow as G, huqin as H, huqin_grow as W

WAVE = (np.sin(np.arange(9600) / 9), 48000)
ALL = {f"{i}/{t}/1_1_{n}_2_0_{take}" for i in (*H.INSTRUMENTS, *W.UNHEARD) for n, t in enumerate(H.NAMES) for take in range(30)}


def clips(monkeypatch):
    monkeypatch.setattr(H, "samples", lambda raw: WAVE)
    monkeypatch.setattr(H, "path", lambda x, end: SimpleNamespace(read_bytes=lambda: b""))


def test_players_are_kept_apart_and_nothing_is_used_twice():
    filmed = {n for n in ALL if not n.endswith("_7")}                     # some clips have no video and were not there for the check to choose
    d = W.choose(ALL, filmed)
    learn = [x for b in W.BUILDS for r in d["rounds"][b] for x in r]
    seen = {x["name"] for part in H.choose(filmed) for x in part}
    names = [x["name"] for x in learn + d["eval"]]
    assert len(set(names)) == len(names) and not seen & set(names)
    assert {x["instrument"] for x in learn} == set(H.INSTRUMENTS) and {x["instrument"] for x in d["eval"]} == set(W.UNHEARD)
    assert all(Counter(x["gold"] for x in r) == dict.fromkeys(H.NAMES, W.EACH) for b in W.BUILDS for r in d["rounds"][b])
    assert Counter(x["gold"] for x in d["eval"]) == dict.fromkeys(H.NAMES, W.TEST) and all(x["name"].startswith(x["group"] + "_") for x in d["eval"])


def test_the_generator_sees_the_experts_sub_type_and_the_labeler_only_the_sound(monkeypatch):
    clips(monkeypatch)
    x, y = W.item("Erhu-1/Port/1_1_8_2_1_1", "a0-00"), W.item("Erhu-1/Pizz/1_1_10_3_0_1", "a0-01")
    ask = W.lesson([], [x, y], [{"label": "Vibrato", "reason": "it wavers"}, {"label": "Pizz", "reason": "plucked"}], 1)[0]["content"]
    text = "\n".join(p["text"] for p in ask if p["type"] == "text")
    assert "Clip 1 (WRONG), 0.20 s. Expert: Port (down). Agent: Vibrato. Agent's reason: it wavers" in text and "Clip 2 (right)" in text
    assert sum(p["type"] == "image_url" for p in ask) == 2 and "1_1_8" not in text and W.lesson([], [y], [{"label": "Pizz", "reason": ""}], 1) is None
    book, _ = G.apply([], [{"op": "add", "kind": "general", "do": "listen for a slide", "clips": [1, 2]}, {"op": "add", "kind": "general", "do": "x", "clips": [1]}])
    sent = []
    monkeypatch.setattr(W.Agent, "each", lambda self, items, tag, message, parse, empty, key="photos", by_item=False: sent.append((key, message(items[0]))) or [empty])
    W.Agent(None).label([x], book, "t")
    W.Agent(None).meets([x], [{"rid": "K1", "kind": "edge", "when": "it slides", "do": "d", "why": None}], "t")
    assert len(book) == 1 and [k for k, _ in sent] == [W.MAIN] * 2
    for _, m in sent:
        assert Counter(p["type"] for p in m[0]["content"]) == {"input_audio": 1, "text": 1}
    label, meets = (m[0]["content"][1]["text"] for _, m in sent)
    assert "listen for a slide" in label and "resiliently" in label and "(down)" not in label and "[K1] it slides" in meets and "Port" not in meets


def test_growth_starts_from_the_published_descriptions(tmp_path, monkeypatch):
    class Fake(W.Agent):
        def label(self, items, book, tag, guide=True, key=""):
            return [{"label": x["gold"] if x["gold"] == "Pizz" and guide or any(e["rid"][0] == "K" for e in book) else "Vibrato", "reason": ""} for x in items]

        def meets(self, items, book, tag):
            return [[] for _ in items]

        def generate(self, messages, name):
            return [{"op": "add", "kind": "general", "do": "count the notes", "clips": [1, 2]}]
    clips(monkeypatch)
    monkeypatch.setattr(G, "OUT", tmp_path)
    monkeypatch.setattr(W, "OUT", tmp_path)
    items = [W.item(f"Zhuihu/{t}/1_1_1_1_0_{n}", f"e{n}") for t in ("Pizz", "Trill") for n in range(10)]
    start = lambda b: [{"rid": "H1", "kind": "earlier", "when": None, "do": "old", "why": None}]
    G.experiment(Fake(SimpleNamespace(used=lambda: 0.0)), {b: [items] * 2 for b in W.BUILDS}, items, start, W.lesson, "huqin_grow.json", base="guide",
                 steps=(("guide", {}), ("none", {"guide": False})), second="")
    d = json.loads((tmp_path / "huqin_grow.json").read_text())
    assert G.score(d, "guide") == .5 and G.score(d, "none") == 0 and G.diff(d, "book", "guide")[0] == G.diff(d, "book", "earlier")[0] == .5
    W.report()
