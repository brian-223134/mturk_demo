"""Can the labelers judge a surgical frame against published criteria, and is there room for a Playbook? Check of Endoscapes-CVS201 (12-28)

Frames of laparoscopic gallbladder removals. Three clinical experts judged on their own whether each of the three criteria of the critical view of
safety is met (Cohen's kappa 0.33, 0.53, 0.44). An item is one frame and one criterion: met or not? Only judgments that all three share are used.
  met       a frame that all three call met, at most PER_VIDEO per video and criterion, at least APART frames (30 s) from each other
  not met   the frame of the same video nearest in time, at least APART away, that all three call not met; so neither the patient nor the
            camera gives the answer away. Frames before any criterion could be judged were marked "not met" by rule and not looked at by the
            experts (annotation protocol, 4.3); the data do not say which, and the nearest frame makes them less likely
Train videos only, PAIRS pairs per criterion. Guessing is right for half.

Conditions, main labeler for images: none (a one-line name of the criterion), guide (+ the published checklist of the criterion), and
unrelated (+ guide + the Playbook of the two earlier projects, which says nothing about surgery). Second labeler: none and guide.

Fixed before the run, on the main labeler with the guide. The data set goes on to a growth experiment when all four hold:
  sees         right on at least SEES of the items
  room         right on at most ROOM of the items
  comes back   at least half of the wrong answers are the same mistake (criterion, wrongly met or wrongly not met) as MIX or more others and
               that mistake comes from at least VIDEOS videos. Only six mistakes are possible, so this is easy to pass
  bears text   right on at most LOSS less with the unrelated rules added; new here, because in the audio data any added text made answers worse

Result: failed, the main labeler called all 120 items not met. `compare` was added after that to tell two reasons apart and does not change the
verdict: both frames of a pair are shown together, in both orders, with the checklist, and the labeler picks the one that meets the criterion.
Fixed before it was run: at least SEES of the picks right and the 95% interval (videos redrawn) above half = the labeler sees the difference and
only sets the bar too high, which a Playbook might correct; otherwise it does not see the difference, and the data set is put on hold.

  SB_BUDGET_USD=... ./run_debate_env.sh endoscapes run [--cap 0.5]       # paid; writes runs/projects/endoscapes.json
  SB_BUDGET_USD=... ./run_debate_env.sh endoscapes compare [--cap 0.5]   # paid, same cap; writes runs/projects/endoscapes_compare.json
  ./run_debate_env.sh endoscapes report
"""
import ast
import csv
import json
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import beans as B, beans_grow as G, cumulate as M, debate, llm, speech_grow
from .common import ROOT, read_jsonl
from .projects import OUT

TAG = "projects/endoscapes"
DATA = ROOT / "ext_data" / "raw" / "endoscapes"
PAIRS, PER_VIDEO, APART = 20, 2, 750                    # the videos have 25 frames per second
SEES, ROOM, MIX, VIDEOS, LOSS = 0.60, 0.80, 4, 3, 0.05
MAIN, SECOND = B.LABELERS
JOBS = ((MAIN, "guide"), (MAIN, "none"), (MAIN, "unrelated"), (SECOND, "guide"), (SECOND, "none"))
NAMES = ("Two structures: two tubular structures are seen connected to the gallbladder.",
         "Hepatocystic triangle: the hepatocystic triangle is cleared of fat and connective tissue.",
         "Cystic plate: the lower part of the gallbladder is separated from the liver bed.")
GUIDE = ("""Definition: the cystic duct and the cystic artery are the only 2 tubular structures connected to the gallbladder.
Not met: (a) not 2 tubular structures; (b) they do not appear tubular because of incomplete dissection, point of view, an instrument in the way, etc.; (c) they are not seen entering the gallbladder for such a reason.
Met: view of 2 tubular structures connected to the gallbladder. It is met even if an extra tubular structure cannot be excluded because of insufficient dissection.
""", """Definition: the hepatocystic triangle is cleared of fat and/or connective tissue so that an unimpeded view of it is obtained.
Not met: (a) no full-thickness dissection, i.e. the underlying anatomy is not visible through the dissected windows; (b) other structures running between the cystic duct and the cystic artery, or between the cystic artery and the cystic plate, cannot be confirmed or excluded.
Met: 2 full-thickness dissected windows (between the cystic duct and the cystic artery, and between the cystic artery and the cystic plate) are verified by sight or by an instrument passed through. With a single tubular structure connected to the gallbladder there are not 2 windows, but the criterion can still be met.
""", """Definition: the lower part of the gallbladder is divided from the liver bed to expose the cystic plate.
Not met: (a) the cystic plate is not visible along the whole inferior margin of the gallbladder because of incomplete anterior or posterior dissection, an instrument or blood in the way, etc.; (b) other structures running on the cystic plate cannot be confirmed or excluded.
Met: the cystic plate is visible below the whole inferior margin of the gallbladder, from anterior to posterior view. It should resemble a hanging gallbladder. A fatty or thick cystic plate, or a dissection close to the gallbladder, does not prevent it.
""")                                                    # Mascagni et al. (2021), arXiv 2106.10916, section 6, slightly shortened
PROMPT = """# Task
The picture is one frame from a video of a laparoscopic gallbladder removal, before anything is clipped or cut. Surgeons check three criteria of the critical view of safety. Judge one of them, only from what this frame shows.
Criterion: {NAME}

{GUIDE}# Required output (JSON)
{"reason": "what you see that decides it, at most 50 words", "met": "yes" | "no"}"""

WHICH = """# Task
The two pictures are frames from the same video of a laparoscopic gallbladder removal, before anything is clipped or cut. Surgeons check three criteria of the critical view of safety. All experts agree that exactly one of the two frames meets the criterion below. Decide which one, only from what the frames show.
Criterion: {NAME}

{GUIDE}
# Required output (JSON)
{"reason": "the difference that decides it, at most 50 words", "met": 1 | 2}"""


########## frames ##########

def shared(row):
    """Per criterion the judgment that the three experts share, or None."""
    votes = [ast.literal_eval(row[f"cvs_annotator_{a}"]) for a in (1, 2, 3)]
    return [bool(float(v[0])) if len({float(x) for x in v}) == 1 else None for v in zip(*votes)]


def pairs(rows, pairs_per=PAIRS, per_video=PER_VIDEO, seed=5):
    """rows: [{"vid", "frame", "shared"}] -> items, each frame that meets a criterion with the nearest one of its video that does not."""
    rng, out = random.Random(seed), []
    for c in range(3):
        by = defaultdict(lambda: {True: [], False: []})
        for r in rows:
            if r["shared"][c] is not None:
                by[r["vid"]][r["shared"][c]].append(r["frame"])
        found = []                                                         # per video its pairs, so that every video is used once before any is used twice
        for vid in sorted(by):
            mine, no = [], set(by[vid][False])
            for f in rng.sample(sorted(by[vid][True]), len(by[vid][True])):
                near = [g for g in no if abs(g - f) >= APART]
                if len(mine) < per_video and near and all(abs(f - g) >= APART for g, _ in mine):
                    mine.append((f, min(near, key=lambda g: (abs(g - f), g))))
                    no.discard(mine[-1][1])
            rng.shuffle(mine)
            found.append([(vid, *p) for p in mine])
        rng.shuffle(found)
        order = [v[n] for n in range(per_video) for v in found if len(v) > n]
        for n, (vid, yes, no) in enumerate(order[:pairs_per]):
            out += [{"criterion": c + 1, "vid": vid, "frame": f, "gold": g, "pair": f"{c + 1}-{n}"} for f, g in ((yes, "yes"), (no, "no"))]
    rng.shuffle(out)
    return [{"id": f"frame{i:03}", **x} for i, x in enumerate(out)]


def load(part):
    videos = {str(int(float(v))) for v in (DATA / f"{part}_vids.txt").read_text().split()}
    with open(DATA / "all_metadata.csv") as f:
        return [{"vid": r["vid"], "frame": int(r["frame"]), "shared": shared(r)} for r in csv.DictReader(f)
                if r["is_ds_keyframe"] == "True" and str(int(float(r["vid"]))) in videos]


def path(x, part="train"):
    return DATA / part / f"{x['vid']}_{x['frame']}.jpg"


########## asking ##########

def message(x, jpeg, cond, unrelated=""):
    more = (GUIDE[x["criterion"] - 1] + "\n" if cond != "none" else "") + (unrelated + "\n\n" if cond == "unrelated" else "")
    return [{"role": "user", "content": [B.picture(jpeg), {"type": "text", "text": PROMPT.replace("{NAME}", NAMES[x["criterion"] - 1]).replace("{GUIDE}", more)}]}]


def parse(raw):
    m = re.findall(r'"met"\s*:\s*"?(yes|no|true|false)\b', raw, re.I)
    r = re.search(r'"reason"\s*:\s*"(.*?)"\s*,\s*"met"', raw, re.S)
    return {"label": {"yes": "yes", "true": "yes", "no": "no", "false": "no"}[m[-1].lower()] if m else None, "reason": r.group(1) if r else raw[:300]}


def budget(cap_usd):
    return debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))


def run(cap_usd):
    items = pairs(load("train"))
    cap = budget(cap_usd)
    other, out = G.view(speech_grow.earlier("a"), speech_grow.KINDS), {"items": items, "answers": {}}

    def one(job):
        key, cond, x = job
        try:
            return parse(debate.caller(cap, f"{TAG}/{cond}", [], tries=4)(key, "label", message(x, path(x).read_bytes(), cond, other)))
        except llm.LLMError as e:
            print("  no answer:", x["id"], key, str(e)[:200], flush=True)
            return {"label": None, "reason": ""}
    try:
        for key, cond in JOBS:
            if one((key, cond, items[0]))["label"] is None:                # a setting that a provider refuses shows here
                print(f"{key}/{cond}: the first item has no usable answer, skipped", flush=True)
                continue
            with ThreadPoolExecutor(12) as ex:
                out["answers"][f"{key}/{cond}"] = list(ex.map(one, [(key, cond, x) for x in items]))
            print(f"{key}/{cond} done, used ${cap.used():.4f}", flush=True)
    except debate.CapReached as e:
        print("stopped:", e)
    out["cost"] = cap.used()
    (OUT / "endoscapes.json").write_text(json.dumps(out, ensure_ascii=False))
    print(f"cost ${cap.used():.4f} of ${cap_usd}")



def both_orders(items):
    """Each pair twice, the frame that meets the criterion first and second."""
    by = defaultdict(dict)
    for x in items:
        by[x["pair"]][x["gold"]] = x
    return [{"pair": k, "criterion": p["yes"]["criterion"], "vid": p["yes"]["vid"], "frames": [p[g]["frame"] for g in order], "gold": order.index("yes") + 1}
            for k, p in sorted(by.items()) for order in (("yes", "no"), ("no", "yes"))]


def which(x, first, second):
    text = WHICH.replace("{NAME}", NAMES[x["criterion"] - 1]).replace("{GUIDE}", GUIDE[x["criterion"] - 1])
    return [{"role": "user", "content": [{"type": "text", "text": "Frame 1"}, B.picture(first), {"type": "text", "text": "Frame 2"}, B.picture(second), {"type": "text", "text": text}]}]


def compare(cap_usd):
    asks, cap = both_orders(pairs(load("train"))), budget(cap_usd)
    out = {"asks": asks, "answers": {}}

    def one(job):
        key, x = job
        raw = debate.caller(cap, f"{TAG}/compare", [], tries=4)(key, "label", which(x, *(path({"vid": x["vid"], "frame": f}).read_bytes() for f in x["frames"])))
        m = re.findall(r'"met"\s*:\s*"?(?:frame )?([12])\b', raw, re.I)
        return {"label": int(m[-1]) if m else None, "reason": raw[:400]}
    for key in (MAIN, SECOND):
        with ThreadPoolExecutor(12) as ex:
            out["answers"][key] = list(ex.map(one, [(key, x) for x in asks]))
        out["cost"] = cap.used()
        (OUT / "endoscapes_compare.json").write_text(json.dumps(out, ensure_ascii=False))
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def picks(asks, answers):
    """-> (share right, low, high): each order counts once, videos redrawn"""
    hits = [{"group": x["vid"], "d": a["label"] == x["gold"]} for x, a in zip(asks, answers)]
    return (sum(h["d"] for h in hits) / len(hits), *M.interval([{"project": "", "repeat": "", "order": "", "rows": hits}]))


def right(items, answers):
    return sum(a["label"] == x["gold"] for x, a in zip(items, answers)) / len(items)


def verdict(items, guide, unrelated):
    wrong = defaultdict(list)
    for x, a in zip(items, guide):
        if a["label"] != x["gold"]:
            wrong[x["criterion"], x["gold"]].append(x["vid"])
    n, back = sum(map(len, wrong.values())), sum(len(v) for v in wrong.values() if len(v) > MIX and len(set(v)) >= VIDEOS)
    share, loss = right(items, guide), right(items, guide) - right(items, unrelated)
    return {"right": share, "wrong": n, "back": back, "loss": loss, "mistakes": {k: (len(v), len(set(v))) for k, v in wrong.items()},
            "pass": {"sees": share >= SEES, "room": share <= ROOM, "comes back": n > 0 and back >= n / 2, "bears text": loss <= LOSS + 1e-9}}


def report():
    d = json.loads((OUT / "endoscapes.json").read_text())
    items, got = d["items"], d["answers"]
    print(f"{len(items)} items, {len({x['vid'] for x in items})} videos")
    for k, v in got.items():
        cell = lambda c, g: f"{sum(a['label'] == g for x, a in zip(items, v) if (x['criterion'], x['gold']) == (c, g))}/{sum((x['criterion'], x['gold']) == (c, g) for x in items)}"
        print(f"{k:18} right {right(items, v):.1%}, says met {sum(a['label'] == 'yes' for a in v)}, no answer {sum(a['label'] is None for a in v)}  "
              + "  ".join(f"C{c}: met {cell(c, 'yes')}, not met {cell(c, 'no')}" for c in (1, 2, 3)))
    if f"{MAIN}/unrelated" in got:
        t = verdict(items, got[f"{MAIN}/guide"], got[f"{MAIN}/unrelated"])
        print(f"main labeler with the guide: right {t['right']:.1%}, same mistake again {t['back']} of {t['wrong']}, lost with unrelated rules {t['loss']:+.1%}")
        print("  " + ", ".join(f"{q}: {'yes' if v else 'no'}" for q, v in t["pass"].items()))
        print("  mistakes (criterion, experts): (number, videos)", t["mistakes"])
    for key, a, b in ((MAIN, "none", "guide"), (MAIN, "guide", "unrelated"), (SECOND, "none", "guide")):
        if f"{key}/{a}" in got and f"{key}/{b}" in got:
            c = Counter((p["label"] == x["gold"], q["label"] == x["gold"]) for x, p, q in zip(items, got[f"{key}/{a}"], got[f"{key}/{b}"]))
            print(f"{key}: from {a} to {b} fixes {c[False, True]}, breaks {c[True, False]}")
    print(f"cost ${d['cost']:.4f}")
    if (OUT / "endoscapes_compare.json").exists():
        d = json.loads((OUT / "endoscapes_compare.json").read_text())
        for key, got in d["answers"].items():
            share, lo, hi = picks(d["asks"], got)
            print(f"{key} picks the frame that meets the criterion: {share:.1%} ({lo:.1%} to {hi:.1%}) of {len(got)}, says the first {sum(a['label'] == 1 for a in got)}, "
                  f"no answer {sum(a['label'] is None for a in got)} -> {'sees the difference' if share >= SEES and lo > .5 else 'does not see it'}; "
                  + ", ".join(f"C{c} {sum(a['label'] == x['gold'] for x, a in zip(d['asks'], got) if x['criterion'] == c)}/{sum(x['criterion'] == c for x in d['asks'])}" for c in (1, 2, 3)))
        print(f"cost ${d['cost']:.4f}")
