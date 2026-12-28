"""Can the labelers hear a wrong sound, and is there room for a Playbook? Check of the first audio data set (12-28)

speechocean762: Mandarin speakers read English sentences; five experts judged every sound of every word on their own. Not used here are the
scores (ratings). An item is one word of a recording with its sounds numbered: which sound is wrong, or none? The labeler gets the whole recording.
  wrong word  at least CLEAR experts call exactly one sound incorrect or missed, and at most one expert objects to any other
  right word  no expert objects to anything; the same word read by another speaker, so that the text alone does not help
Train part only, at most MOST wrong words per speaker and per word. Guessing "none" is right for half of the items.

Three labelers, the main one for audio first, and two conditions:
  none    the task with the experts' definition of a wrong sound (a heavy accent is not wrong)
  guide   the same with published findings on English spoken by Mandarin speakers (GUIDE, from a systematic review of 19 studies)
Also asked of the main labeler: the same items without the recording (blind).

Fixed before the run, on the main labeler with the guide. The data set goes on to a growth experiment when all three hold:
  hears        says rightly for at least HEARS of the items whether there is a wrong sound (guessing gives half)
  room         names the right sound, or none, for at most ROOM of the items
  comes back   at least half of the wrong answers concern a sound that SAME or more wrong answers concern: the experts' wrong sound, or the
               accused sound when the word was right
If only another labeler hears, that is reported as a lead to be checked on new items, not as a pass.

The first run passed the first two and missed the third by one answer (20 of 42). `recheck` asks again, once: PAIRS new pairs from recordings that
the first run did not use, the main labeler, the same three criteria, and the new items alone decide. Fixed before it was run: a second miss
puts the data set on hold.

  SB_BUDGET_USD=... ./run_debate_env.sh speech run [--cap 0.5]           # paid; writes runs/projects/speech.json
  SB_BUDGET_USD=... ./run_debate_env.sh speech recheck [--cap 1.5]       # paid; writes runs/projects/speech_recheck.json
  ./run_debate_env.sh speech report                                      # both runs
"""
import base64
import json
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import debate, llm
from .common import ROOT, read_jsonl
from .projects import OUT

TAG, GROW_TAG = "projects/speech", "projects/speechgrow"      # the recheck counts toward the growth experiment's cap
DATA = ROOT / "ext_data" / "raw" / "speechocean" / "speechocean762"
LABELERS = tuple(debate._MODELS.get("listeners") or {})       # "listeners" in models.local.json, the main one first
PAIRS, CLEAR, MOST = 60, 4, 4
HEARS, ROOM, SAME = 0.60, 0.80, 3
GUIDE = """# Published findings on English spoken by Mandarin speakers
- Vowels: contrasting vowels are produced very close to each other, above all IY-IH and EH-AE, also UW-UH. IH tends to be too low and back; AE too far back, with little difference from EH; UW is often heard as UH or OW. AH, OW and AO tend to be lower and further back.
- An extra schwa-like vowel is added after a final consonant, most often after T, then D, and in final clusters.
- Consonants are left out, more often at the end of a word, above all T and D and in clusters of three.
- Voicing errors are the most common consonant error: final B, D, G and P, T, K are hard to tell apart. Initial P, T, K have a shorter puff of air.
- L, W and final R are articulated differently.
"""      # Wang et al. (2025), Speech Communication 167, 103168: section 4 and appendix B
PROMPT = """# Task
A Mandarin speaker reads an English sentence{AUDIO}. Judge one word of it.
Sentence: {SENTENCE}
Word: {WORD}
Sounds of the word (ARPAbet): {SOUNDS}

Is one of these sounds wrong? A sound is wrong when it is pronounced as another sound or left out. A sound that is right but has a heavy accent is not wrong. At most one sound of this word is wrong; often none is.

{GUIDE}# Required output (JSON)
{"heard": "how the word sounds in the recording, at most 30 words", "wrong": the number of the wrong sound, or 0 if none is wrong}"""


########## items ##########

def votes(word):
    """-> (experts who call each sound incorrect or missed, number of inserted sounds they noted)"""
    n, inserted = [0] * len(word["ref-phones"].split()), 0
    for marked in word["phones"]:
        i = 0
        for t in re.findall(r"\([^)]*\)|\{[^}]*\}|\[[^\]]*\]|[^\s(){}\[\]]+", marked):
            if t[0] == "[":
                inserted += 1
                continue
            size = len(t.strip("(){}").split())
            if t[0] == "(":
                for j in range(i, i + size):
                    n[j] += 1
            i += size
    return n, inserted


def words(details, utterances, speaker):
    """-> (wrong words, {text: right words}), each word as an item without an id"""
    wrong, right = [], defaultdict(list)
    for u in utterances:
        ws = details[u]["words"]
        for i, w in enumerate(ws):
            v, inserted = votes(w)
            if len(v) < 2:
                continue
            same = [k for k, o in enumerate(ws) if o["text"] == w["text"]]
            item = {"utt": u, "speaker": speaker[u], "word": w["text"], "sentence": " ".join(o["text"] for o in ws), "nth": [same.index(i) + 1, len(same)],
                    "sounds": [re.sub(r"\d", "", p) for p in w["ref-phones"].split()], "gold": 0}
            bad = [k for k, n in enumerate(v) if n >= CLEAR]
            if len(bad) == 1 and inserted <= 1 and all(n <= 1 for k, n in enumerate(v) if k != bad[0]):
                wrong.append({**item, "gold": bad[0] + 1})
            elif not any(v) and not inserted:
                right[w["text"]].append(item)
    return wrong, right


def choose(wrong, right, pairs=PAIRS, seed=5, without=(), most=MOST):
    """`pairs` wrong words, each with the same word read right by another speaker, mixed. No recording in `without` is used."""
    wrong, right = [x for x in wrong if x["utt"] not in without], {w: [y for y in ys if y["utt"] not in without] for w, ys in right.items()}
    rng, out, per, used = random.Random(seed), [], Counter(), set()
    for x in rng.sample(wrong, len(wrong)):
        fits = [y for y in right.get(x["word"], []) if y["speaker"] != x["speaker"] and (y["utt"], *y["nth"]) not in used]
        if len(out) == 2 * pairs or not fits or per["s", x["speaker"]] >= most or per["w", x["word"]] >= most:
            continue
        y = rng.choice(fits)
        used.add((y["utt"], *y["nth"]))
        per["s", x["speaker"]] += 1
        per["w", x["word"]] += 1
        out += [{**x, "pair": len(out) // 2}, {**y, "pair": len(out) // 2}]
    rng.shuffle(out)
    return [{"id": f"word{i:03}", **x} for i, x in enumerate(out)]


def load(part):
    details = json.loads((DATA / "resource" / "scores-detail.json").read_text())
    speaker = dict(line.split() for line in (DATA / part / "utt2spk").read_text().splitlines())
    return words(details, sorted(speaker), speaker)


########## asking ##########

def recording(x):
    return (DATA / "WAVE" / f"SPEAKER{x['speaker']}" / f"{x['utt']}.WAV").read_bytes()


def message(x, guide, wav=None, more="", text=PROMPT):
    """more: a Playbook, or the situations when `text` asks which of them hold"""
    nth, of = x["nth"]
    for k, v in {"{AUDIO}": "; you hear the recording" if wav else ". The recording is missing, so give your best guess", "{SENTENCE}": x["sentence"],
                 "{WORD}": x["word"] + (f" (number {nth} of {of} in the sentence)" if of > 1 else ""),
                 "{SOUNDS}": ", ".join(f"{i} {p}" for i, p in enumerate(x["sounds"], 1)), "{GUIDE}": (GUIDE + "\n" if guide else "") + (more + "\n\n" if more else ""), "{LOOKS}": more}.items():
        text = text.replace(k, v)
    sound = [{"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}}] if wav else []
    return [{"role": "user", "content": sound + [{"type": "text", "text": text}]}]


def parse(raw, x):
    m = re.search(r'"wrong"\s*:\s*"?(\d+)', raw)
    n = int(m.group(1)) if m else None
    h = re.search(r'"heard"\s*:\s*"(.*?)"\s*,\s*"wrong"', raw, re.S)
    return {"wrong": n if n is not None and n <= len(x["sounds"]) else None, "heard": h.group(1) if h else raw[:200]}


def run(cap_usd, again=False):
    first = choose(*load("train"))
    items = choose(*load("train"), without={x["utt"] for x in first}) if again else first
    tag, name = (GROW_TAG, "speech_recheck.json") if again else (TAG, "speech.json")
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(tag + "/")))
    out = {"items": items, "answers": {}}
    jobs = [(k, c) for k in (LABELERS[:1] if again else LABELERS) for c in ("guide", "none")]
    if not again:
        jobs.insert(2, (LABELERS[0], "blind"))

    def one(job):
        key, cond, x = job
        wav = None if cond == "blind" else recording(x)
        try:
            return parse(debate.caller(cap, f"{tag}/{cond}", [], tries=4)(key, "label", message(x, cond == "guide", wav)), x)
        except llm.LLMError as e:
            print("  no answer:", x["id"], key, str(e)[:200], flush=True)
            return {"wrong": None, "heard": ""}
    try:
        for key, cond in jobs:
            if one((key, cond, items[0]))["wrong"] is None:        # a setting that a provider refuses shows here
                print(f"{key}/{cond}: the first item has no usable answer, skipped", flush=True)
                continue
            with ThreadPoolExecutor(12) as ex:
                out["answers"][f"{key}/{cond}"] = list(ex.map(one, [(key, cond, x) for x in items]))
            print(f"{key}/{cond} done, used ${cap.used():.4f}", flush=True)
    except debate.CapReached as e:
        print("stopped:", e)
    out["cost"] = cap.used()
    (OUT / name).write_text(json.dumps(out, ensure_ascii=False))
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def concerned(x, a):
    """The sound a wrong answer is about."""
    n = x["gold"] or a["wrong"]
    return x["sounds"][n - 1] if n else None


def verdict(items, answers):
    rows = list(zip(items, answers))
    hears = sum(a["wrong"] is not None and (a["wrong"] > 0) == (x["gold"] > 0) for x, a in rows) / len(rows)
    right = sum(a["wrong"] == x["gold"] for x, a in rows) / len(rows)
    about = Counter(concerned(x, a) for x, a in rows if a["wrong"] != x["gold"])
    back = sum(n for s, n in about.items() if s and n >= SAME)
    return {"hears": hears, "right": right, "wrong": sum(about.values()), "back": back, "about": about,
            "pass": {"hears": hears >= HEARS, "room": right <= ROOM, "comes back": sum(about.values()) > 0 and back >= sum(about.values()) / 2}}


def report():
    for name in ("speech.json", "speech_recheck.json"):
        if (OUT / name).exists():
            print(f"== {name}")
            show(json.loads((OUT / name).read_text()))


def show(d):
    items = d["items"]
    print(f"{len(items)} words, {sum(x['gold'] > 0 for x in items)} with a wrong sound, {len({x['speaker'] for x in items})} speakers, {len({x['word'] for x in items})} words")
    for k, got in d["answers"].items():
        t = verdict(items, got)
        bad = [(x, a) for x, a in zip(items, got) if x["gold"]]
        print(f"{k:14} wrong or not {t['hears']:.1%}, exact {t['right']:.1%}; "
              f"of {len(bad)} wrong words: says wrong {sum((a['wrong'] or 0) > 0 for _, a in bad)}, right sound {sum(a['wrong'] == x['gold'] for x, a in bad)}; "
              f"right words accused {sum((a['wrong'] or 0) > 0 for x, a in zip(items, got) if not x['gold'])}; no answer {sum(a['wrong'] is None for a in got)}")
        print(f"   wrong answers {t['wrong']}, about a repeated sound {t['back']}  " + "  ".join(f"{q} {'yes' if v else 'no'}" for q, v in t["pass"].items())
              + "   " + ", ".join(f"{s} {n}" for s, n in t["about"].most_common(12)))
    for k in dict.fromkeys(k.split("/")[0] for k in d["answers"]):
        if f"{k}/none" in d["answers"] and f"{k}/guide" in d["answers"]:
            rows = [(a["wrong"] == x["gold"], b["wrong"] == x["gold"]) for x, a, b in zip(items, d["answers"][f"{k}/none"], d["answers"][f"{k}/guide"])]
            print(f"{k}: the guide fixes {sum(b and not a for a, b in rows)}, breaks {sum(a and not b for a, b in rows)}")
    print(f"cost ${d['cost']:.4f}")
