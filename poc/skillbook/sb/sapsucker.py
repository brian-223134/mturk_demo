"""Can the labelers name the bird in a boxed call, by ear or from the spectrogram, and is there room for a Playbook? Check of Sapsucker Woods (12-28)

Hour-long recordings of a forest and wetland in the northeastern United States; experts drew a box in time and frequency around every call they knew
and named the species. Used are boxes of 0.4 to 6 s in the first SPAN seconds of a recording (the archive can only be unpacked from the start) with no
box of another species within APART s. The species are the ten with the most such recordings on both halves of the dates; guessing is right for 10%.
Every other date (HELD) stays unused for a growth experiment, and `pick` and `judge` share no recording.
  pick    PER calls per species: which input and which text work best for the main labeler?
  judge   as many other calls: the criteria are read here

Inputs   sound     the box with PAD s before and after; only the pitches of the box and half an octave around them, wind and insects evened out to a
                   flat hiss, all at the same peak level (the plain clips were mostly wind, seen before any answer was asked for)
         picture   the same sound drawn: spectrogram with the box, and loudness
         both
Texts    none      the names of the species only
         guide     + the published descriptions of their voices
The times and frequencies of the box are given in every condition; `box` is the control that gets nothing else. Date, hour and file name are not told.

Fixed before the run, on the main labeler. The input and text with the most right answers on `pick` are taken (on a tie the earlier ones above). The
data set goes on to a growth experiment when all five hold; the first four are those of huqin.py, the fifth was added there afterwards and is part of
the rule here:
  sees         on `judge` right on at least 30%, and on at least 10% more than with the box alone
  room         right on at most 80%
  comes back   at least half of the wrong answers are a mix-up that occurs 3 times or more, in 2 or more recordings
  bears text   right on at most 5% less with unrelated rules added (Playbook of the first two projects, as for huqin)
  tells apart  two calls side by side, one of each species of a mix-up that occurs 4 times or more, both orders, same input: at least half of the
               mix-ups that the boxes alone do not give away are told apart in 70% of the picks, and over all of them the 95% interval is above half.
               When no mix-up occurs that often there is nothing to ask and this one is left out.
Beside them, not part of the rule: the other inputs on `judge`, so that ear and eye can be compared on 200 calls, and the second labeler.
Two sound tasks went on to growth before and the Playbook hurt in both. If the picture does clearly better than the sound, hearing was the limit.

Result (12-28, $0.35): does not go on, four of the five fail. Best on `pick` was both inputs with the guide (26%); on `judge` it is right on 23%, with the
box alone on 15%, and 7% less with unrelated rules. 36 of the 77 wrong answers are mix-ups that come back; side by side one of five usable mix-ups is
told apart (63.0%, 56.5 to 69.0). 43 of 100 answers are Common Yellowthroat. The picture does not rescue it: -11.0% against the sound for the main labeler,
+7.5% for the second, which reaches 16%. Looked at afterwards: the main labeler is no better on the clearer half of the calls.

  .venv/bin/python -m sb.sapsucker                                   # free; downloads the starts of the recordings it needs (macOS: afconvert)
  SB_BUDGET_USD=... ./run_debate_env.sh sapsucker run [--cap 0.5]    # paid; writes runs/projects/sapsucker.json
  ./run_debate_env.sh sapsucker report
"""
import base64
import csv
import io
import json
import random
import re
import struct
import subprocess
import tempfile
import wave
import zipfile
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import beans_grow as G, cumulate as M, debate, huqin as H, llm, speech_grow
from .common import ROOT, read_jsonl
from .projects import OUT

TAG = "projects/sapsucker"
DATA = ROOT / "ext_data" / "raw" / "sapsucker"
SOURCE = "https://zenodo.org/api/records/7018484/files/{}/content"           # CC BY 4.0
SPAN, APART, PAD, PER, RATE = 600, .5, .5, 10, 32000
LOW, HIGH = 300, 12000                                                       # Hz, of the picture
MAIN, SECOND = speech_grow.MAIN, speech_grow.SECOND
INPUTS, TEXTS = ("sound", "picture", "both"), ("none", "guide")
NAMES = {"amecro": "American Crow", "blujay": "Blue Jay", "ovenbi1": "Ovenbird", "amegfi": "American Goldfinch", "rewbla": "Red-winged Blackbird",
         "grycat": "Gray Catbird", "amerob": "American Robin", "bkcchi": "Black-capped Chickadee", "norcar": "Northern Cardinal", "comyel": "Common Yellowthroat"}
GUIDE = """# Published descriptions of the voices
- American Crow: a raucous "caw-caw"; flat or falling, simple.
- Blue Jay: raucous "jay-jay", harsh cries, a musical "queedle-queedle", chirps, rattles and whistles; flat or falling. It can imitate the scream of hawks.
- Ovenbird: a loud, staccato, ringing chant that repeats "teacher, teacher, teacher"; also chirps.
- American Goldfinch: a bright "per-chick-o-ree" of four syllables, given in flight; musical, plaintive, high calls.
- Red-winged Blackbird: a rich, nasal "o-ka-leeee" whose last note is drawn out; also chatters, chirps, screams, trills and whistles.
- Gray Catbird: a long, irregular run of musical and mechanical notes, sometimes mimicking other birds; as a call a cat-like mewing.
- American Robin: rich caroling notes that rise and fall, "cheer-up, cheerily", repeated; also chirps and whistles.
- Black-capped Chickadee: a clear whistled "fee-bee", the second note lower and often doubled; as a call a buzzy "chick-a-dee-dee-dee".
- Northern Cardinal: rich whistles, "what-cheer, cheer, cheer" or a repeated "purty" or "sweet"; as a call a metallic chip.
- Common Yellowthroat: loud and fast, "witchity-witchity-witchity-witchity-wit"; as calls a sharp chip and a low, rough note.
"""                                                                          # shortened from the "Songs and Calls" of each species in the Audubon Field Guide
SEEN = ("Time runs from left to right over the whole clip. Upper part: spectrogram, brighter is louder, pitch rises upwards on a logarithmic scale from 300 Hz to 12 kHz; "
        "the white rectangle is the box. Lower part: loudness. The white marks at the bottom edge are 0.1 s apart.")
GIVEN = {"box": "The clip itself is missing, so give your best guess.", "sound": "You hear the clip.", "picture": "You see the sound of the clip as a picture. " + SEEN,
         "both": "You hear the clip and see it as a picture. " + SEEN}
PROMPT = """# Task
A microphone recorded the birds of a forest and wetland in the northeastern United States. An expert drew a box around one bird: {BOX}. {GIVEN} Which species is in the box?
Species: {NAMES}

{MORE}# Required output (JSON)
{"reason": "what in the clip decides it, at most 40 words", "species": "one of the names above"}"""
WHICH = """# Task
Two clips from microphones in a forest and wetland in the northeastern United States. In each an expert drew a box around one bird, and one of the two species below is in the box of clip 1, the other in the box of clip 2.
Clip 1: {BOX1}. Clip 2: {BOX2}. {GIVEN}
{LINES}
In which clip is the {MISSED}?

# Required output (JSON)
{"reason": "the difference that decides it, at most 40 words", "clip": 1 | 2}"""


########## calls ##########

def calls(rows):
    """rows of annotations.csv -> the usable boxes, {"file", "from", "to", "low", "high", "gold"}"""
    by = defaultdict(list)
    for r in rows:
        by[r["Filename"]].append((float(r["Start Time (s)"]), float(r["End Time (s)"]), float(r["Low Freq (Hz)"]), float(r["High Freq (Hz)"]), r["Species eBird Code"]))
    return [{"file": f, "from": a, "to": b, "low": lo, "high": hi, "gold": NAMES[s]} for f, v in sorted(by.items()) for a, b, lo, hi, s in sorted(v)
            if s in NAMES and .4 <= b - a <= 6 and a > 1 and b < SPAN - 1 and not any(o != s and p < b + APART and q > a - APART for p, q, _, _, o in v)]


def choose(boxes, dates, per=PER, seed=5):
    """-> (pick, judge); dates: every date of the collection. Only every other date is used, and a recording serves one of the two sets."""
    rng, use = random.Random(seed), set(sorted(dates)[::2])
    by = defaultdict(lambda: defaultdict(list))
    for x in boxes:
        if x["file"].split("_")[2] in use:
            by[x["gold"]][x["file"]].append(x)
    side = {}
    for gold in sorted(by, key=lambda g: (len(by[g]), g)):                    # the species with the fewest recordings first
        for f in rng.sample(sorted(by[gold]), len(by[gold])):
            if f not in side:
                have = [sum(side.get(o) == s for o in by[gold]) for s in (0, 1)]
                side[f] = int(have[1] < have[0]) if have[0] != have[1] else rng.randrange(2)
    out = []
    for s, part in enumerate(("pick", "judge")):
        chosen = []
        for gold in NAMES.values():
            some = [rng.sample(v, len(v)) for f, v in sorted(by[gold].items()) if side[f] == s]
            rng.shuffle(some)
            turn = [v[n] for n in range(per) for v in some if len(v) > n][:per]                 # one call of every recording before a second one
            assert len(turn) == per, f"too few calls of {gold}"
            chosen += turn
        rng.shuffle(chosen)
        out.append([{"id": f"{part}{i:03}", **x, "instrument": x["file"]} for i, x in enumerate(chosen)])     # huqin.verdict counts "instrument"
    return out


def load():
    rows = list(csv.DictReader((DATA / "annotations.csv").open()))
    return choose(calls(rows), {r["Filename"].split("_")[2] for r in rows})


def path(x):
    return DATA / "clips" / f"{x['file'][:7]}_{x['from']}_{x['to']}.npy"


def contents():
    """{file: [offset, packed size]} of the archive, kept on disk"""
    kept = DATA / "contents.json"
    if not kept.exists():
        with zipfile.ZipFile(io.BufferedReader(H.Remote(SOURCE.format("soundscape_data.zip")), 4 << 20)) as z:
            kept.write_text(json.dumps({i.filename: [i.header_offset, i.compress_size] for i in z.infolist()}))
    return json.loads(kept.read_text())


def start(entry, seconds):
    """The first `seconds` of a recording and a little more. Its file is packed as a whole, so only its beginning can be unpacked by itself."""
    offset, size = entry[:2]
    n = int(size * seconds / 3600 * 1.15) + 500_000
    while True:
        raw = H.fetch(SOURCE.format("soundscape_data.zip"), offset, offset + min(n, size + 1500))[0]
        at = 30 + sum(struct.unpack("<HH", raw[26:30]))
        with tempfile.TemporaryDirectory() as d:
            packed, plain = Path(d) / "a.flac", Path(d) / "a.wav"
            packed.write_bytes(zlib.decompressobj(-15).decompress(raw[at:]))
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16", packed, plain], check=True, capture_output=True)
            with wave.open(str(plain)) as w:
                if (w.getframerate(), w.getnchannels()) != (RATE, 1):
                    raise ValueError("unexpected sound format")
                x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        if len(x) >= (seconds + 1) * RATE or n > size:
            return x
        n *= 2


def prepare(items):
    (DATA / "clips").mkdir(parents=True, exist_ok=True)
    where, need = contents(), defaultdict(list)
    for x in items:
        if not path(x).exists():
            need[x["file"]].append(x)

    def one(job):
        f, some = job
        sound = start(where[f], max(x["to"] for x in some) + PAD)
        for x in some:
            np.save(path(x), sound[int((x["from"] - PAD) * RATE):int((x["to"] + PAD) * RATE)])
        print(f"{f}: {len(some)} calls", flush=True)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, need.items()))


def clear(x, low, high):
    """Only the pitches from low to high and half an octave around them, the steady noise made equally loud at every pitch, at the same peak level"""
    x = x / 2 ** 15
    frames = np.lib.stride_tricks.sliding_window_view(x, 1024)[::256] * np.hanning(1024)
    quiet = np.percentile(abs(np.fft.rfft(frames)) ** 2, 20, axis=0)         # what is there most of the time ...
    at = np.arange(len(quiet))
    floor = np.array([np.median(quiet[max(int(k / 1.4), 1):int(k * 1.4) + 2]) for k in at])       # ... and around that pitch, so that a steady note stays
    f, hz = np.fft.rfft(x), np.arange(len(x) // 2 + 1) * RATE / len(x)
    f *= ((hz >= max(low / 2 ** .5, 200)) & (hz <= high * 2 ** .5)) / np.sqrt(np.interp(hz, at * RATE / 1024, floor) + 1e-12)
    x = np.fft.irfft(f, len(x))
    return x / max(abs(x).max(), 1e-9)


########## asking ##########

def box(x):
    return f"it goes from {PAD} s to {PAD + x['to'] - x['from']:.1f} s of a clip of {2 * PAD + x['to'] - x['from']:.1f} s, and from {x['low']:.0f} to {x['high']:.0f} Hz"


def shown(x, given):
    """The parts of a message that hold the clip"""
    if given == "box":
        return []
    s = clear(np.load(path(x)), x["low"], x["high"])
    drawn = lambda: base64.b64encode(H.drawing(s, RATE, low=LOW, high=HIGH, box=(PAD, PAD + x["to"] - x["from"], x["low"], x["high"]))).decode()
    return ([H.heard(s, RATE)] if given != "picture" else []) + ([{"type": "image_url", "image_url": {"url": "data:image/png;base64," + drawn()}}] if given != "sound" else [])


def fill(text, **words):
    for k, v in words.items():
        text = text.replace("{" + k + "}", v)
    return text


def message(x, given, text, unrelated=""):
    more = (GUIDE + "\n" if text == "guide" else "") + (unrelated + "\n\n" if unrelated else "")
    return [{"role": "user", "content": shown(x, given) + [{"type": "text", "text": fill(PROMPT, BOX=box(x), GIVEN=GIVEN[given], NAMES=", ".join(NAMES.values()), MORE=more)}]}]


def which(ask, clips, given):
    parts = [p for i, x in enumerate(clips, 1) for some in [shown(x, given)] if some for p in [{"type": "text", "text": f"Clip {i}"}, *some]]
    lines = [r for r in GUIDE.split("\n") if r.startswith((f"- {ask['missed']}:", f"- {ask['taken']}:"))]
    text = fill(WHICH, BOX1=box(clips[0]), BOX2=box(clips[1]), GIVEN=GIVEN[given].replace("the clip", "the clips").replace("The clip itself is", "The clips themselves are"),
                LINES="\n".join(lines), MISSED=ask["missed"])
    return [{"role": "user", "content": parts + [{"type": "text", "text": text}]}]


def parse(raw):
    m = re.findall(r'"species"\s*:\s*"([^"]+)"', raw)
    r = re.search(r'"reason"\s*:\s*"(.*?)"\s*,\s*"species"', raw, re.S)
    plain = lambda s: re.sub("[^a-z]", "", s.lower())
    return {"label": {plain(n): n for n in NAMES.values()}.get(plain(m[-1])) if m else None, "reason": r.group(1) if r else raw[:300]}


def parse_clip(raw):
    m = re.findall(r'"clip"\s*:\s*"?(?:clip )?([12])\b', raw, re.I)
    return {"label": int(m[-1]) if m else None, "reason": raw[:400]}


def best(items, answers):
    """(input, text) of the main labeler with the most right answers; on a tie the earlier one"""
    return max(((i, t) for i in INPUTS for t in TEXTS), key=lambda c: H.right(items, answers[f"{MAIN}/{c[0]}/{c[1]}"]))


def run(cap_usd):
    pick, judge = load()
    prepare(pick + judge)
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))
    other = G.view(speech_grow.earlier("a"), speech_grow.KINDS)
    out = {"pick": {"items": pick, "answers": {}}, "judge": {"items": judge, "answers": {}}}

    def each(part, name, key, items, make, read):
        def one(x):
            try:
                return read(debate.caller(cap, f"{TAG}/{part}", [], tries=4)(key, "label", make(x)))
            except llm.LLMError as e:
                print("  no answer:", x.get("id"), key, str(e)[:200], flush=True)
                return {"label": None, "reason": ""}
        with ThreadPoolExecutor(12) as ex:
            out[part]["answers"][name] = list(ex.map(one, items))
        out["cost"] = cap.used()
        (OUT / "sapsucker.json").write_text(json.dumps(out, ensure_ascii=False))
        print(f"{part} {name} done, used ${cap.used():.4f}", flush=True)
        return out[part]["answers"][name]

    def ask(part, key, given, text, extra=""):
        return each(part, f"{key}/{given}/{text}{extra}", key, out[part]["items"], lambda x: message(x, given, text, other if extra else ""), parse)
    try:
        for given in INPUTS:
            for text in TEXTS:
                ask("pick", MAIN, given, text)
        given, text = out["best"] = best(pick, out["pick"]["answers"])
        print("best on pick:", given, text, flush=True)
        plain = ask("judge", MAIN, given, text)
        ask("judge", MAIN, given, text, "+unrelated")
        ask("judge", MAIN, "box", text)
        clips = {x["id"]: x for x in pick + judge}
        asks = H.pairs([{**x, "instrument": ""} for x in clips.values()], Counter((x["gold"], a["label"]) for x, a in zip(judge, plain) if a["label"] != x["gold"]),
                       {k: x["to"] - x["from"] for k, x in clips.items()})
        out["apart"] = {"items": asks, "answers": {}}
        for g in (given, "box") if asks else ():
            each("apart", g, MAIN, asks, lambda a: which(a, [clips[c] for c in a["clips"]], g), parse_clip)
        for g in INPUTS:                                                     # from here on for comparison only
            if g != given:
                ask("judge", MAIN, g, text)
        for part in ("judge", "pick"):
            for g in INPUTS:
                ask(part, SECOND, g, text)
    except debate.CapReached as e:
        print("stopped:", e)


########## report ##########

def verdict(d):
    """The five criteria: huqin.verdict and, under "apart", huqin.hears (None when there was nothing to ask)"""
    name, got = "/".join([MAIN, *d["best"]]), d["judge"]["answers"]
    t = H.verdict(d["judge"]["items"], got[name], got[name + "+unrelated"], got[f"{MAIN}/box/{d['best'][1]}"])
    asks, said = d["apart"]["items"], d["apart"]["answers"]
    t["apart"] = H.hears(asks, said[d["best"][0]], said["box"]) if asks else None
    if t["apart"]:
        t["pass"]["tells apart"] = t["apart"]["enough"]
    return t


def between(d, key, one, two, text):
    """Right with input `two` minus right with input `one`, over both sets; recordings redrawn -> (difference, low, high)"""
    rows = [{"group": x["file"], "d": (b["label"] == x["gold"]) - (a["label"] == x["gold"])} for part in ("pick", "judge")
            for x, a, b in zip(d[part]["items"], *(d[part]["answers"][f"{key}/{g}/{text}"] for g in (one, two)))]
    return sum(r["d"] for r in rows) / len(rows), *M.interval([{"project": "", "repeat": "", "order": "", "rows": rows}])


def report():
    d = json.loads((OUT / "sapsucker.json").read_text())
    for part in ("pick", "judge"):
        items = d[part]["items"]
        print(f"{part}: {len(items)} calls from {len({x['file'] for x in items})} recordings")
        for k, v in d[part]["answers"].items():
            by = {t.split()[-1]: sum(a["label"] == t == x["gold"] for x, a in zip(items, v)) for t in NAMES.values()}
            print(f"  {k:28} right {H.right(items, v):.1%}, no answer {sum(a['label'] is None for a in v)}, by species {by}, says {Counter(a['label'] for a in v).most_common(4)}")
    if len(d.get("apart", {}).get("answers", {})) == 2 or d.get("apart", {}).get("items") == []:
        t = verdict(d)
        print(f"{'/'.join(d['best'])} on new calls: right {t['right']:.1%}, mix-ups that come back {t['back']} of {t['wrong']}, lost with unrelated rules {t['loss']:+.1%}")
        print("  mix-ups (is, answered):", t["mistakes"].most_common(12))
        for k, v in (t["apart"] or {"by": {}})["by"].items():
            print(f"  side by side, {k[0]} taken for {k[1]}: {v} {'left out, the box gives it away' if k not in t['apart']['used'] else 'told apart' if k in t['apart']['heard'] else 'not told apart'}")
        if t["apart"]:
            print(f"  over those not left out: right {t['apart']['right']:.1%} ({t['apart']['low']:.1%} to {t['apart']['high']:.1%})")
        print("  " + ", ".join(f"{q}: {'yes' if v else 'no'}" for q, v in t["pass"].items()), "->", "goes on" if all(t["pass"].values()) else "does not go on")
    for key in (MAIN, SECOND):
        for two in ("picture", "both"):
            if all(f"{key}/{g}/{d['best'][1]}" in d[p]["answers"] for g in ("sound", two) for p in ("pick", "judge")):
                print(f"{key}: {two} - sound {'{:+.1%} ({:+.1%} to {:+.1%})'.format(*between(d, key, 'sound', two, d['best'][1]))} on both sets")
    print(f"cost ${d['cost']:.4f}")


if __name__ == "__main__":
    prepare([x for part in load() for x in part])
