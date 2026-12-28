"""Can the labelers name the playing technique of a huqin clip, from which input, and is there room for a Playbook? Check of CCOM-HuQin (12-28)

Clips of 0.1 to 6 s in which a professional player was told which technique to play, so the answer is certain. The ten techniques with at least 500
clips are used (the other three have 199 clips together); guessing is right for 10%. Instruments of four players; the clips of the other three
players and of two more instruments stay unused for a growth experiment.
  pick    PER clips per technique, spread over the instruments: which input and which text work best for the main labeler?
  judge   as many other clips: the criteria below are read here, so that choosing the best of six does not flatter the result

Inputs   sound     the clip, all at the same peak level, with a short silence before and after (the shortest clips last 0.13 s)
         picture   the same sound drawn: spectrogram and loudness over time, no sound
         frames    the sound and FRAMES pictures from the front camera, spread evenly over the clip
Texts    none      the names of the techniques only
         guide     + the published descriptions
The length of the clip is given in every condition, and it says something about the technique; `length` is the control that gets nothing else.
File names, which hold the answer, are never shown.

Fixed before the run, on the main labeler
  The input and text with the most right answers on `pick` is taken (on a tie the earlier one in the lists above). On `judge` it is asked again, and once
  more with unrelated rules added (Playbook of the first two projects). The data set goes on to a growth experiment when all four hold on `judge`:
  sees         right on at least SEES of the clips, three times guessing, and on at least GAIN more than with the length alone (same text)
  room         right on at most ROOM of the clips
  comes back   at least half of the wrong answers are a mix-up (this technique taken for that one) that occurs MIX times or more, on 2 or more instruments
  bears text   right on at most LOSS less with the unrelated rules added

Result: all four hold (sound with the guide, 34%), but 94 of 100 answers are one of four techniques, the other six are never right, and reasons
describe things that are not in the clip. `compare` was added after that to see whether the labeler hears the difference at all; it does not change
the verdict. For every mix-up that occurs OFTEN times or more on `judge`: two clips of the same instrument and of similar length, one of each
technique, both orders, with the two descriptions; which one is the technique that was missed? The control gets the two lengths only.
Fixed before it was run: a mix-up that the control gets right in HEARS of the picks says nothing about hearing and is left out. Among the others the
labeler hears a mix-up when at least HEARS of its picks are right. It hears enough for a growth experiment when that holds for at least half of
them, and over all their picks the 95% interval (pairs redrawn) is above half; otherwise a Playbook would describe differences that it cannot
hear, and the data set is put on hold for this labeler.
Result: it hears enough, but only just: three of six mix-ups, one of them exactly at HEARS and one (DuanG) where the clip was the shorter one in every
pair, so that its length may have helped; 74% of the picks are right (69% to 79%).

  .venv/bin/python -m sb.huqin                                       # free; downloads the clips it needs into ext_data/raw/huqin (needs macOS for the frames)
  SB_BUDGET_USD=... ./run_debate_env.sh huqin run [--cap 0.5]        # paid; writes runs/projects/huqin.json
  SB_BUDGET_USD=... ./run_debate_env.sh huqin compare [--cap 0.5]    # paid, same cap; writes runs/projects/huqin_compare.json
  ./run_debate_env.sh huqin report
"""
import base64
import http.client
import io
import json
import random
import re
import struct
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import beans as B, beans_grow as G, cumulate as M, debate, llm, speech_grow
from .common import ROOT, read_jsonl
from .projects import OUT

TAG = "projects/huqin"
DATA = ROOT / "ext_data" / "raw" / "huqin"
SOURCE = "https://zenodo.org/records/11387046/files/{}?download=1"          # CC BY-NC-SA 4.0, non-commercial academic research only
ARCHIVES = {"wav": "CCOM-HuQin-v2.0.1-audios.zip", "mp4": "CCOM-HuQin-v2.0-videos-front-SinglePT.zip"}
INSTRUMENTS = ("Erhu-1", "Erhu-2", "Gaohu", "SopranoBanhu", "AltoBanhu")
PER, FRAMES, WIDTH, QUIET = 10, 6, 640, 0.25
SEES, GAIN, ROOM, MIX, LOSS = 0.30, 0.10, 0.80, 3, 0.05
OFTEN, HEARS = 4, 0.70
MAIN, SECOND = speech_grow.MAIN, speech_grow.SECOND
INPUTS, TEXTS = ("sound", "picture", "frames"), ("none", "guide")
NAMES = {"Tremolo": "颤弓", "DianG": "垫弓", "DunG": "顿弓", "DuanG": "断弓", "TiaoG": "跳弓", "PaoG": "抛弓", "Vibrato": "揉弦", "Port": "滑音", "Trill": "颤音", "Pizz": "拨弦"}
GUIDE = """# Published descriptions of the techniques
Bowing techniques, told apart by loudness over time:
- Tremolo: quickly pulls and pushes the bow alternately; continuous loudness peaks one after another, the first bow accented.
- DianG: quickly swings the right wrist to produce two or three short and light notes in succession after a dotted (longer) note.
- DunG (similar to martelé): holds the bow against the string with pressure and releases it explosively; a sharp, biting attack, more accented than TiaoG and DuanG. Short.
- DuanG (similar to detaché): constant pressure against the string; a steady sound.
- TiaoG (similar to spiccato): lets the bow bounce lightly upon the string. Short, the bow is lifted immediately.
- PaoG (similar to ricochet): a TiaoG, the bow is lifted, then lowered and moved rapidly in the opposite direction, like a hoof stamp; two separate loudness peaks with minor noise of the bow stick hitting the sound box.
Fingering techniques, told apart by pitch over time:
- Vibrato: a regular and periodic pitch change, by rolling, pressing or sliding the finger; often on a sustained note.
- Port (portamento): a finger slides on the string from one note to another without a discrete pitch shift; up, down, up and back, or down and back.
- Trill: a finger is held on one note and another note is hit resiliently, once (two or three notes in 0.5 s), a couple of times (about five notes in 1 s) or for several seconds (ten or more notes in 3 to 5 s).
- Pizz (pizzicato): the string is plucked with a finger; the loudness peak comes instantly and falls off slowly, no pitch change.
Easily confused: a Trill that hits the other note once with Port (down and back), and a Trill with Vibrato. Vibrato starts gently, a Trill with a sudden motion.
"""                                                        # Zhang et al. (2023), doi 10.5334/tismir.146, sections 3, 6.1.3 and 7, shortened
GIVEN = {"length": "The clip itself is missing, so give your best guess.", "sound": "You hear the clip.",
         "picture": "You see the sound of the clip as a picture; time runs from left to right over the whole clip. Upper part: spectrogram, brighter is louder, pitch rises upwards on a "
                    "logarithmic scale from 150 Hz to 9.6 kHz. Lower part: loudness. The white marks at the bottom edge are 0.1 s apart.",
         "frames": "You hear the clip and see {FRAMES} pictures from the front camera, in order and spread evenly over the clip."}
PROMPT = """# Task
A professional player performs one playing technique on a huqin (Chinese bowed string instrument). The clip lasts {SECONDS} s. {GIVEN} Which technique is it?
Techniques: {NAMES}

{MORE}# Required output (JSON)
{"reason": "what in the clip decides it, at most 40 words", "technique": "one of the names above, without the characters"}"""

WHICH = """# Task
Two clips of the same huqin (Chinese bowed string instrument) by the same professional player. {GIVEN} One of the two techniques below is performed in clip 1, the other in clip 2.
{LINES}
In which clip is it {MISSED}?

# Required output (JSON)
{"reason": "the difference that decides it, at most 40 words", "clip": 1 | 2}"""


########## clips ##########

def fetch(url, first, last, tries=6):
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Range": f"bytes={first}-{last}"}), timeout=30) as r:
                return r.read(), int(r.headers["content-range"].split("/")[1])
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError) as e:   # also a connection that drops half way
            if n == tries - 1 or getattr(e, "code", 429) not in (429, 500, 502, 503, 504):
                raise
            time.sleep(5 * (n + 1))


class Remote(io.RawIOBase):
    """Just enough of a file for zipfile to read the table of contents of an archive that stays where it is."""

    def __init__(self, url):
        self.url, self.at, self.size = url, 0, fetch(url, 0, 0)[1]

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, to, whence=0):
        self.at = (0, self.at, self.size)[whence] + to
        return self.at

    def readinto(self, buffer):
        n = min(len(buffer), self.size - self.at)
        if n <= 0:
            return 0
        buffer[:n] = fetch(self.url, self.at, self.at + n - 1)[0]
        self.at += n
        return n


def contents():
    """{"wav" | "mp4": {"Erhu-1/Trill/1_1_9_...": [offset, packed size, method, crc]}}, kept on disk"""
    kept = DATA / "contents.json"
    if not kept.exists():
        got = {}
        for kind, name in ARCHIVES.items():
            with zipfile.ZipFile(io.BufferedReader(Remote(SOURCE.format(name)), 4 << 20)) as z:
                got[kind] = {"/".join(i.filename.split("/")[-3:])[:-4]: [i.header_offset, i.compress_size, i.compress_type, i.CRC]
                             for i in z.infolist() if "SinglePT/" in i.filename and i.filename.endswith("." + kind)}
        DATA.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(got))
    return json.loads(kept.read_text())


def member(kind, entry):
    offset, size, method, crc = entry
    raw = fetch(SOURCE.format(ARCHIVES[kind]), offset, offset + size + 1500)[0]
    start = 30 + sum(struct.unpack("<HH", raw[26:30]))
    raw = raw[start:start + size]
    raw = zlib.decompress(raw, -15) if method == 8 else raw
    if zlib.crc32(raw) != crc:
        raise ValueError("damaged download")
    return raw


def choose(names, per=PER, seed=5):
    """names: "Erhu-1/Trill/1_1_9_..." -> (pick, judge), `per` clips per technique each, the instruments in turn"""
    rng, sets = random.Random(seed), ([], [])
    for t in NAMES:
        by = defaultdict(list)
        for n in sorted(names):
            if n.split("/")[0] in INSTRUMENTS and n.split("/")[1] == t:
                by[n.split("/")[0]].append(n)
        for v in by.values():
            rng.shuffle(v)
        turn = [v[i:i + 2] for i in range(0, 2 * per, 2) for v in by.values() if len(v) > i + 1][:per]
        for two in turn:                                                   # two clips of an instrument, one for each part
            for s, name in zip(sets, two):
                s.append(name)
    out = []
    for part, s in zip(("pick", "judge"), sets):
        rng.shuffle(s)
        out.append([{"id": f"{part}{i:03}", "name": n, "instrument": n.split("/")[0], "gold": n.split("/")[1]} for i, n in enumerate(s)])
    return out


def path(x, end):
    return DATA / "clips" / (x["name"].replace("/", "-") + end)


def prepare(items, video):
    """Downloads what is missing: the sound, and with `video` the frames (the video itself is not kept)."""
    where = contents()
    (DATA / "clips").mkdir(parents=True, exist_ok=True)

    def one(x):
        if not path(x, ".wav").exists():
            path(x, ".wav").write_bytes(member("wav", where["wav"][x["name"]]))
        if video and not path(x, f"_{FRAMES - 1}.jpg").exists() and not path(x, ".mp4").exists():
            path(x, ".mp4").write_bytes(member("mp4", where["mp4"][x["name"]]))
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(one, items))
    films = [path(x, ".mp4") for x in items if path(x, ".mp4").exists()]
    if films:
        subprocess.run(["swift", str(Path(__file__).with_name("frames.swift")), str(FRAMES), str(WIDTH), str(DATA / "clips"), *map(str, films)], check=True)
        for f in films:
            f.unlink()


########## sound and picture ##########

def samples(raw):
    """The files are 48 kHz, mono, 32-bit integers."""
    at, form = 12, None
    while raw[at:at + 4] != b"data":
        if raw[at:at + 4] == b"fmt ":
            form = struct.unpack("<HHIIHH", raw[at + 8:at + 24])
        at += 8 + struct.unpack("<I", raw[at + 4:at + 8])[0]
    if (form[0], form[1], form[5]) != (1, 1, 32):
        raise ValueError(f"unexpected sound format {form}")
    x = np.frombuffer(raw[at + 8:at + 8 + struct.unpack("<I", raw[at + 4:at + 8])[0]], dtype="<i4") / 2 ** 31
    return x / max(abs(x).max(), 1e-9), form[2]


def sound(x, rate):
    quiet = np.zeros(int(QUIET * rate))
    data = (np.concatenate([quiet, x, quiet]) * .9 * 32767).astype("<i2").tobytes()
    return b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, 2 * rate, 2, 16) + b"data" + struct.pack("<I", len(data)) + data


def drawing(x, rate, width=900, height=512, window=2048, low=150, high=9600, box=None):
    """Grey picture: spectrogram (low to high Hz, 70 dB), a line, loudness, marks every 0.1 s. box: (from s, to s, from Hz, to Hz) is outlined, and its loudest point is white."""
    pad = np.concatenate([np.zeros(window // 2), x, np.zeros(window // 2)])
    at = np.linspace(0, len(x) - 1, width).astype(int)
    cut = np.stack([pad[a:a + window] for a in at])
    power = abs(np.fft.rfft(cut * np.hanning(window), 4 * window))
    f = np.geomspace(high, low, height) * 4 * window / rate
    k = f.astype(int)
    p = (power[:, k] * (1 - f + k) + power[:, k + 1] * (f - k)).T
    top = p.max()
    if box:
        left, right = (min(max(int(t * rate / len(x) * width), 0), width - 1) for t in box[:2])
        under, over = (min(max(int(np.log(high / max(v, 1)) / np.log(high / low) * height), 0), height - 1) for v in box[2:])
        top = p[over:under + 1, left:right + 1].max()
    upper = (np.clip(1 + 20 * np.log10(p / top + 1e-9) / 70, 0, 1) * 255).astype(np.uint8)
    if box:
        upper[[over, under], left:right + 1] = upper[over:under + 1, left] = upper[over:under + 1, right] = 255
    loud = np.sqrt((cut[:, window // 2 - 240:window // 2 + 240] ** 2).mean(1))
    lower = np.where(np.arange(120)[:, None] >= 119 - loud / loud.max() * 115, 200, 0).astype(np.uint8)
    marks = np.zeros((14, width), np.uint8)
    for t in np.arange(0, len(x) / rate, .1):
        marks[:, int(t * rate / len(x) * width):][:, :2] = 255
    return png(np.vstack([upper, np.full((8, width), 128, np.uint8), lower, marks]))


def png(grey):
    part = lambda kind, d: struct.pack(">I", len(d)) + kind + d + struct.pack(">I", zlib.crc32(kind + d))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", grey.shape[1], grey.shape[0], 8, 0, 0, 0, 0))
            + part(b"IDAT", zlib.compress(b"".join(b"\0" + r.tobytes() for r in grey))) + part(b"IEND", b""))


########## asking ##########

def heard(wave, rate):
    return {"type": "input_audio", "input_audio": {"data": base64.b64encode(sound(wave, rate)).decode(), "format": "wav"}}


def message(x, given, text, unrelated=""):
    wave, rate = samples(path(x, ".wav").read_bytes())
    parts = []
    if given in ("sound", "frames"):
        parts.append(heard(wave, rate))
    if given == "picture":
        parts.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(drawing(wave, rate)).decode()}})
    if given == "frames":
        parts += [B.picture(path(x, f"_{k}.jpg").read_bytes()) for k in range(FRAMES)]
    more = (GUIDE + "\n" if text == "guide" else "") + (unrelated + "\n\n" if unrelated else "")
    ask = PROMPT
    for k, v in {"{SECONDS}": f"{len(wave) / rate:.2f}", "{GIVEN}": GIVEN[given].replace("{FRAMES}", str(FRAMES)), "{NAMES}": ", ".join(f"{k} ({v})" for k, v in NAMES.items()), "{MORE}": more}.items():
        ask = ask.replace(k, v)
    return [{"role": "user", "content": parts + [{"type": "text", "text": ask}]}]


def parse(raw):
    m = re.findall(r'"technique"\s*:\s*"\s*([A-Za-z]+)', raw)
    r = re.search(r'"reason"\s*:\s*"(.*?)"\s*,\s*"technique"', raw, re.S)
    return {"label": {n.lower(): n for n in NAMES}.get(m[-1].lower()) if m else None, "reason": r.group(1) if r else raw[:300]}


def best(items, answers):
    """The input and text of the main labeler with the most right answers; on a tie the earlier one."""
    return max(((i, t) for i in INPUTS for t in TEXTS), key=lambda c: right(items, answers[f"{MAIN}/{c[0]}/{c[1]}"]))


def budget(cap_usd):
    return debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))


def run(cap_usd):
    pick, judge = choose(set(contents()["wav"]) & set(contents()["mp4"]))
    prepare(pick, True)
    prepare(judge, False)
    cap = budget(cap_usd)
    other, out = G.view(speech_grow.earlier("a"), speech_grow.KINDS), {"pick": {"items": pick, "answers": {}}, "judge": {"items": judge, "answers": {}}}

    def ask(part, key, given, text, extra=""):
        def one(x):
            try:
                return parse(debate.caller(cap, f"{TAG}/{part}", [], tries=4)(key, "label", message(x, given, text, other if extra else "")))
            except llm.LLMError as e:
                print("  no answer:", x["id"], key, str(e)[:200], flush=True)
                return {"label": None, "reason": ""}
        with ThreadPoolExecutor(12) as ex:
            out[part]["answers"][f"{key}/{given}/{text}{extra}"] = list(ex.map(one, out[part]["items"]))
        out["cost"] = cap.used()
        (OUT / "huqin.json").write_text(json.dumps(out, ensure_ascii=False))
        print(f"{part} {key}/{given}/{text}{extra} done, used ${cap.used():.4f}", flush=True)
    try:
        for given in INPUTS:
            for text in TEXTS:
                ask("pick", MAIN, given, text)
        given, text = out["best"] = best(pick, out["pick"]["answers"])
        print("best on pick:", given, text, flush=True)
        prepare(judge, given == "frames")
        ask("judge", MAIN, given, text)
        ask("judge", MAIN, given, text, "+unrelated")
        ask("judge", MAIN, "length", text)
        ask("judge", SECOND, given, text)
        for given in INPUTS:                                               # for comparison only
            ask("pick", SECOND, given, "guide")
    except debate.CapReached as e:
        print("stopped:", e)
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


def pairs(items, mistakes, seconds):
    """items: every clip used so far; mistakes: {(played, answered): n}; seconds: id -> length. Same instrument, each clip once per mix-up, the closest lengths first."""
    asks = []
    for (missed, taken), n in sorted(mistakes.items(), key=lambda kv: (-kv[1], kv[0])):
        if n < OFTEN or not taken:
            continue
        near = sorted((abs(seconds[x["id"]] - seconds[y["id"]]), x["id"], y["id"]) for x in items for y in items
                      if (x["gold"], y["gold"]) == (missed, taken) and x["instrument"] == y["instrument"])
        used = set()
        for _, a, b in near:
            if not {a, b} & used:
                used |= {a, b}
                asks += [{"missed": missed, "taken": taken, "pair": f"{a}-{b}", "clips": c, "gold": c.index(a) + 1} for c in ([a, b], [b, a])]
    return asks


def which(ask, waves):
    """waves: [(samples, rate)] of the two clips, or two lengths in seconds for the control"""
    parts, given = [], "You hear both, clip 1 first."
    if isinstance(waves[0], tuple):
        for i, w in enumerate(waves, 1):
            parts += [{"type": "text", "text": f"Clip {i}"}, heard(*w)]
    else:
        given = "The clips themselves are missing, so give your best guess: clip 1 lasts {:.2f} s, clip 2 lasts {:.2f} s.".format(*waves)
    lines = {n: next(r for r in GUIDE.split("\n") if r.startswith(f"- {n} ") or r.startswith(f"- {n}:")) for n in (ask["missed"], ask["taken"])}
    text = WHICH.replace("{GIVEN}", given).replace("{LINES}", "\n".join(lines[n] for n in sorted(lines))).replace("{MISSED}", ask["missed"])
    return [{"role": "user", "content": parts + [{"type": "text", "text": text}]}]


def compare(cap_usd):
    d, cap = json.loads((OUT / "huqin.json").read_text()), budget(cap_usd)
    items, waves = d["pick"]["items"] + d["judge"]["items"], {}
    for x in items:
        waves[x["id"]] = samples(path(x, ".wav").read_bytes())
    seconds = {k: len(w) / r for k, (w, r) in waves.items()}
    name = "/".join([MAIN, *d["best"]])
    asks = pairs(items, Counter((x["gold"], a["label"]) for x, a in zip(d["judge"]["items"], d["judge"]["answers"][name]) if a["label"] != x["gold"]), seconds)
    out = {"asks": asks, "answers": {}}

    def one(job):
        given, ask = job
        raw = debate.caller(cap, f"{TAG}/compare", [], tries=4)(MAIN, "label", which(ask, [(waves if given == "sound" else seconds)[c] for c in ask["clips"]]))
        m = re.findall(r'"clip"\s*:\s*"?(?:clip )?([12])\b', raw, re.I)
        return {"label": int(m[-1]) if m else None, "reason": raw[:400]}
    for given in ("sound", "length"):
        with ThreadPoolExecutor(12) as ex:
            out["answers"][given] = list(ex.map(one, [(given, a) for a in asks]))
        out["cost"] = cap.used()
        (OUT / "huqin_compare.json").write_text(json.dumps(out, ensure_ascii=False))
        print(f"{given} done, used ${cap.used():.4f}", flush=True)


########## report ##########

def hears(asks, sound, length):
    """-> {"by": {(missed, taken): (right by sound, right by length, asked)}, "used": the mix-ups that length does not give away, "heard", "right", "low", "high", "enough"}"""
    by = defaultdict(list)
    for x, a, b in zip(asks, sound, length):
        by[x["missed"], x["taken"]].append((a["label"] == x["gold"], b["label"] == x["gold"], x["pair"]))
    count = {k: (sum(h[0] for h in v), sum(h[1] for h in v), len(v)) for k, v in by.items()}
    used = [k for k, (_, control, n) in count.items() if control < HEARS * n - 1e-9]
    heard = [k for k in used if count[k][0] >= HEARS * count[k][2] - 1e-9]
    hits = [{"group": f"{k} {pair}", "d": hit} for k in used for hit, _, pair in by[k]]
    low, high = M.interval([{"project": "", "repeat": "", "order": "", "rows": hits}]) if hits else (0, 1)
    return {"by": count, "used": used, "heard": heard, "right": sum(h["d"] for h in hits) / max(len(hits), 1), "low": low, "high": high,
            "enough": bool(used) and len(heard) >= len(used) / 2 and low > .5}


def right(items, answers):
    return sum(a["label"] == x["gold"] for x, a in zip(items, answers)) / len(items)


def verdict(items, plain, unrelated, length):
    wrong = defaultdict(list)
    for x, a in zip(items, plain):
        if a["label"] != x["gold"]:
            wrong[x["gold"], a["label"]].append(x["instrument"])
    n = sum(map(len, wrong.values()))
    back = sum(len(v) for (_, said), v in wrong.items() if said and len(v) >= MIX and len(set(v)) >= 2)
    share, loss = right(items, plain), right(items, plain) - right(items, unrelated)
    return {"right": share, "wrong": n, "back": back, "loss": loss, "mistakes": Counter({k: len(v) for k, v in wrong.items()}),
            "pass": {"sees": share >= max(SEES, right(items, length) + GAIN - 1e-9), "room": share <= ROOM, "comes back": n > 0 and back >= n / 2, "bears text": loss <= LOSS + 1e-9}}


def report():
    d = json.loads((OUT / "huqin.json").read_text())
    for part in ("pick", "judge"):
        items = d[part]["items"]
        print(f"{part}: {len(items)} clips, {dict(Counter(x['instrument'] for x in items))}")
        for k, v in d[part]["answers"].items():
            by = {t: sum(a["label"] == t == x["gold"] for x, a in zip(items, v)) for t in NAMES}
            print(f"  {k:28} right {right(items, v):.1%}, no answer {sum(a['label'] is None for a in v)}, by technique {by}, says {dict(Counter(a['label'] for a in v).most_common(4))}")
    if "best" in d:
        name = "/".join([MAIN, *d["best"]])
        got = d["judge"]["answers"]
        if f"{MAIN}/length/{d['best'][1]}" in got:
            t = verdict(d["judge"]["items"], got[name], got[name + "+unrelated"], got[f"{MAIN}/length/{d['best'][1]}"])
            print(f"{name} on new clips: right {t['right']:.1%}, mix-ups that come back {t['back']} of {t['wrong']}, lost with unrelated rules {t['loss']:+.1%}")
            print("  " + ", ".join(f"{q}: {'yes' if v else 'no'}" for q, v in t["pass"].items()))
            print("  mix-ups (played, answered):", t["mistakes"].most_common(12))
    print(f"cost ${d['cost']:.4f}")
    if (OUT / "huqin_compare.json").exists():
        d = json.loads((OUT / "huqin_compare.json").read_text())
        got = d["answers"]
        t = hears(d["asks"], got["sound"], got["length"])
        print("two clips side by side (right by sound, right by length, asked):")
        for k, v in t["by"].items():
            print(f"  {k[0]} taken for {k[1]}: {v} {'left out, the length gives it away' if k not in t['used'] else 'heard' if k in t['heard'] else 'not heard'}")
        print(f"  without those left out: right {t['right']:.1%} ({t['low']:.1%} to {t['high']:.1%}); hears enough: {'yes' if t['enough'] else 'no'}; "
              f"says clip 1 {sum(a['label'] == 1 for a in got['sound'])} of {len(got['sound'])}, no answer {[sum(a['label'] is None for a in v) for v in got.values()]}")
        print(f"cost ${d['cost']:.4f}")


if __name__ == "__main__":
    for clips, video in zip(choose(set(contents()["wav"]) & set(contents()["mp4"])), (True, False)):
        prepare(clips, video)
