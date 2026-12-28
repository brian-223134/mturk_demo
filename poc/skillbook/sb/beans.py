"""Can the labelers read photos at all, and is there room for a Playbook? Check of the first image data set (12-28)

Beans: photos of bean leaves from fields in Uganda, one of three labels. Train photos only, PER_LABEL of each label, in random order. The file
name holds the label, so only the picture itself is sent. Two labelers (the main one for images first), two conditions:
  none    the three label names
  guide   the same with the published symptoms of the two diseases (GUIDE, from three university extension guides)

Fixed before the run, on the main labeler with the guide. The data set goes on to a growth experiment when all three hold:
  sees         right on at least SEES of the photos (guessing gives a third)
  room         right on at most ROOM of the photos
  comes back   at least half of the wrong answers are the same mix-up (expert's label, given label) as MIX or more others. With three labels
               this is easy to pass, so the wrong photos are also looked at by hand
Beside it: what the guide adds (paired by photo), and photos that both labelers get wrong in the same way (a wrong label is possible there).

  SB_BUDGET_USD=... ./run_debate_env.sh beans run [--cap 0.5]            # paid; writes runs/projects/beans.json
  ./run_debate_env.sh beans report
"""
import base64
import json
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import debate, llm
from .common import ROOT, read_jsonl
from .projects import OUT

TAG = "projects/media"                                 # shared with the other data sets of the same approval, so that they share the cap
PHOTOS = ROOT / "ext_data" / "raw" / "beans" / "train"
LABELS = ("angular_leaf_spot", "bean_rust", "healthy")
PER_LABEL, SEES, ROOM, MIX = 33, 0.50, 0.80, 4
LABELERS = (debate.DEBATER, debate.JUDGE)              # the main labeler for images, then the second one
GUIDE = """# Published symptoms
- angular_leaf_spot: begins on leaves as gray to dark brown irregular spots that become angular; centers become necrotic and yellow halos may appear. Lesions are well defined with the typical angular shape. Black spores may develop on the lower leaf surface.
- bean_rust: begins as small, whitish, slightly raised spots that rupture to form reddish brown pustules (about 1/16 inch, cinnamon-brown) containing spores that rub off. Larger pustules are often surrounded by yellow halos.
"""      # Univ. of Kentucky legume guide and Michigan State E-1753 (angular leaf spot); Univ. of Nebraska EC1876 and NDSU PP1820-12 (rust)
PROMPT = """# Task
The photo shows leaves of a common bean plant in a field. Decide which label fits the main leaf.
- angular_leaf_spot: the leaf has the disease angular leaf spot
- bean_rust: the leaf has the disease bean rust
- healthy: the leaf has neither disease

{GUIDE}# Required output (JSON)
{"reason": "what you see on the leaf, at most 50 words", "label": "angular_leaf_spot" | "bean_rust" | "healthy"}"""


def choose(files, seed=3):
    """PER_LABEL photos of each label, mixed. files: {label: [path]}. The id does not tell the label."""
    rng = random.Random(seed)
    items = [{"path": p, "gold": c} for c in LABELS for p in rng.sample(sorted(files[c]), PER_LABEL)]
    rng.shuffle(items)
    return [{"id": f"photo{i:03}", **x} for i, x in enumerate(items)]


def picture(jpeg):
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}}


def message(jpeg, guide, playbook=""):
    text = PROMPT.replace("{GUIDE}", (GUIDE + "\n" if guide else "") + (playbook + "\n\n" if playbook else ""))
    return [{"role": "user", "content": [picture(jpeg), {"type": "text", "text": text}]}]


def parse(raw):
    m = re.findall(r'"label"\s*:\s*"([a-z_ ]+)"', raw, re.I)
    label = m[-1].strip().lower().replace(" ", "_") if m else None
    r = re.search(r'"reason"\s*:\s*"(.*?)"\s*,\s*"label"', raw, re.S)
    return {"label": label if label in LABELS else None, "reason": r.group(1) if r else raw[:300]}


def repeated(items):
    """Wrong answers, and how many of them are the same mix-up as at least MIX others."""
    pairs = Counter((x["gold"], x["label"]) for x in items if x["label"] != x["gold"])
    return sum(pairs.values()), sum(n for n in pairs.values() if n > MIX), pairs


def verdict(items):
    right = sum(x["label"] == x["gold"] for x in items) / len(items)
    wrong, same, _ = repeated(items)
    return {"right": right, "sees": right >= SEES, "room": right <= ROOM, "comes back": wrong > 0 and same >= wrong / 2}


def run(cap_usd):
    items = choose({c: [str(p.relative_to(PHOTOS)) for p in (PHOTOS / c).glob("*.jpg")] for c in LABELS})
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))
    out = {"items": items, "answers": {}}

    def one(job):
        key, guide, x = job
        ask = debate.caller(cap, f"{TAG}/beans/{'guide' if guide else 'none'}", [], tries=4)
        try:
            return parse(ask(key, "label", message((PHOTOS / x["path"]).read_bytes(), guide)))
        except llm.LLMError as e:
            print("  no answer:", x["id"], key, str(e)[:160], flush=True)
            return {"label": None, "reason": ""}
    try:
        for key in LABELERS:
            for guide in (True, False):
                one((key, guide, items[0]))                    # one call first: a setting that a provider refuses shows here
                with ThreadPoolExecutor(12) as ex:
                    out["answers"][f"{key}/{'guide' if guide else 'none'}"] = list(ex.map(one, [(key, guide, x) for x in items]))
                print(key, guide, f"used ${cap.used():.4f}", flush=True)
    except debate.CapReached as e:
        print("stopped:", e)
    out["cost"] = cap.used()
    (OUT / "beans.json").write_text(json.dumps(out, ensure_ascii=False))
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


def report():
    d = json.loads((OUT / "beans.json").read_text())
    rows = {k: [{**x, **a} for x, a in zip(d["items"], v)] for k, v in d["answers"].items()}
    for k, v in rows.items():
        t = verdict(v)
        print(f"{k:14} right {t['right']:.1%}  " + "  ".join(f"{q} {'yes' if t[q] else 'no'}" for q in ("sees", "room", "comes back"))
              + f"  no answer {sum(x['label'] is None for x in v)}")
        print("   per label", {c: f"{sum(x['label'] == c for x in v if x['gold'] == c)}/{PER_LABEL}" for c in LABELS})
        print("   mix-ups", {f"{a} -> {b}": n for (a, b), n in repeated(v)[2].most_common()})
    main, second = LABELERS
    for key in LABELERS:
        if f"{key}/none" in rows and f"{key}/guide" in rows:
            fixed = sum(a["label"] != a["gold"] and b["label"] == b["gold"] for a, b in zip(rows[f"{key}/none"], rows[f"{key}/guide"]))
            broken = sum(a["label"] == a["gold"] and b["label"] != b["gold"] for a, b in zip(rows[f"{key}/none"], rows[f"{key}/guide"]))
            print(f"{key}: the guide fixes {fixed}, breaks {broken}")
    if f"{second}/guide" in rows:
        both = [a for a, b in zip(rows[f"{main}/guide"], rows[f"{second}/guide"]) if a["label"] == b["label"] != a["gold"]]
        print("both labelers give the same wrong label:", len(both), Counter((x["gold"], x["label"]) for x in both).most_common())
    print(f"cost ${d['cost']:.4f}")
