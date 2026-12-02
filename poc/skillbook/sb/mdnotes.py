"""Case notes ("known weak spots") per task, written by the generator from the train case study (w. condition only).

Input per task: the instructions, the markdown guide, the overall error summary, each rule's reproducible effect
(FIXES / BREAKS from mdcase), and three sets of train examples with human labels:
  broken     labels the guide broke (reproducible), with the rules found necessary
  wrong      labels still wrong with the guide (reproducible on rerun where checked), sampled
  unstable   labels that changed when the same request was repeated
The generator returns 3-6 weak spots. They describe situations, never which label is right, so that adding them
to the prompt should not move the labels (checked in the train pilot: C vs E labels).
Output: runs/confx/notes/<task>.json (frozen after this step) and the prompt sent (notes/<task>.prompt.txt).
"""
import json
import random
import re

from . import confx, llm, mdbook, mdcase, render
from .common import GENERATOR, GROUND_TASKS, LIST_TASKS, T, units

MAX_BROKEN, MAX_WRONG, MAX_UNSTABLE = 6, 10, 4
SEC_CHARS, CHUNK_CHARS = 1400, 1600

PROMPT = """You are helping an AI annotator judge how reliable its own labels are.

The annotator labels items for the task below, using the task instructions and an annotation guide (both shown). We compared its labels on a training set with the labels of experienced human annotators. We also checked which guide rules changed which labels, by removing one rule at a time and labeling again, and by repeating the same request.

Write the "known weak spots" for this task: 3 to 6 short statements. Each statement describes a kind of item where the annotator's label often differs from the human label, or where the label is fragile. Requirements:
- Each statement must be checkable from the item alone, without knowing the human label.
- Describe the situation in general terms. Do not quote or paraphrase specific items, names, products or numbers.
- Do not say which label is correct and do not tell the annotator how to change its label. A weak spot only says that the label in that situation is uncertain.
- You may name a guide rule by its opening words when the evidence shows that applying it tends to go wrong in a recognizable situation.
- Base every statement on the evidence below. Prefer patterns that recur across several examples over single cases.

# Task instructions
{instructions}

# Annotation guide
{guide}

# Evidence

## Overall agreement with human annotators (with the guide)
{overall}

## Guide rules: effect found by removing the rule (reproducible label changes only)
{rules}

## Labels the guide broke (the annotator matched the humans without the guide, but not with it)
{broken}

## Labels still different from the humans with the guide
{wrong}

## Labels that changed when the same request was repeated
{unstable}

# Output (JSON)
{{"weak_spots": ["statement", "..."]}}"""


def _cut(s, n):
    s = s.strip()
    return s if len(s) <= n else s[:n].rstrip() + " [...]"


def excerpt(call, i):
    """The part of the item that decides scoring unit i."""
    if call.task in LIST_TASKS:
        head, _, rest = call.item.partition("\n\n## ")
        names = re.findall(r"(?m)^- \[([^\]]+)\] (.*)$", rest)
        name, text = names[i]
        what = "Atomic Fact" if call.task == T["a2"] else "Subquery"
        q = "Is this atomic fact grounded by the chunk?" if what == "Atomic Fact" else "Can this subquery be covered by the chunk?"
        return f"{_cut(head, CHUNK_CHARS)}\n\n{what} [{name}] {text}\n{q}"
    if call.task == T["a1"]:
        return call.item
    parts = re.split(r"(?m)^(?=## )", call.item)
    info = parts[1] if len(parts) > 1 else ""
    if call.task == T["b2"]:       # the rated part is the conversation; the script before it is only context
        script = [p for p in parts if p.startswith("## Original Broadcast Script")]
        conv = [p for p in parts if p.startswith("## Customer Service Conversation")]
        return (_cut(info, 600) + "\n" + (_cut(script[0], 300) + "\n" if script else "")
                + _cut(conv[0] if conv else "", 2 * SEC_CHARS))
    secs = [p for p in parts if re.match(r"## \d+\. ", p)]
    body = secs[i] if secs else "\n".join(parts[2:])
    return _cut(info, 600) + "\n" + _cut(body, SEC_CHARS)


def _show(task, v):
    if task in GROUND_TASKS:
        pos = "Grounded" if task == T["a2"] else "Covered"
        return pos if v else f"Not {pos.lower()}"
    return str(v)


def _gold_text(call, unit, i, g):
    if call.task in GROUND_TASKS:
        return _show(call.task, g)
    d = list(call.schema)[i]
    lab = unit["labels"][f"{call.key}_{d}"]
    return f"{g} (median of workers {lab['ratings']})"


def _block(rows, by_call, title):
    out = []
    for n, r in enumerate(rows, 1):
        c, u = by_call[r["call_id"]]
        line = (f"### {title} {n}\n{excerpt(c, r['i'])}\n\n"
                f"Annotator without guide: {_show(c.task, r['wo'])}; with guide: {_show(c.task, r['w'])}; "
                f"humans: {_gold_text(c, u, r['i'], r['gold'])}")
        if r.get("necessary"):
            line += "\nRules whose removal undid the change: " + ", ".join(
                f'"{_opening(c.task, x)}"' for x in r["necessary"])
        if r.get("w_rerun") is not None and r["w_rerun"] != r["w"]:
            line += f"\nRepeating the same request gave: {_show(c.task, r['w_rerun'])}"
        out.append(line)
    return "\n\n".join(out) or "(none)"


def _opening(task, rid):
    t = dict(mdbook.rules(task))[rid]
    w = t.split()
    return " ".join(w[:12]) + (" ..." if len(w) > 12 else "")


def build_prompt(task):
    rows = mdcase.classify(task, write=False)
    counts = mdcase.rule_counts(rows)
    by_call = {c.call_id: (c, u) for u in units(task, "train") for c in render.calls(task, u)}
    rng = random.Random(11)
    broken = [r for r in rows if r["group"] == "broken" and r["stable"]]
    broken.sort(key=lambda r: (len(r["necessary"]) == 0, len(r["necessary"])))      # attributable ones first
    unstable = [r for r in rows if not r["stable"]]
    rng.shuffle(unstable)
    # still wrong with the guide: unchanged-wrong and moved (both runs wrong)
    ch = confx.changes(task)
    wrong = [{"call_id": x["call_id"], "i": x["i"], "wo": x["pred_a"], "w": x["pred"], "gold": x["gold"]}
             for x in ch if x["group"] in ("same_bad", "moved")]
    if task in GROUND_TASKS:            # balance false positives and false negatives
        fp = [r for r in wrong if r["w"] and not r["gold"]]
        fn = [r for r in wrong if r["gold"] and not r["w"]]
        rng.shuffle(fp); rng.shuffle(fn)
        wrong = (fp[:MAX_WRONG // 2] + fn[:MAX_WRONG // 2])
        wrong = wrong + (fp + fn)[len(wrong):MAX_WRONG] if len(wrong) < MAX_WRONG else wrong
    else:
        rng.shuffle(wrong)
    tab = confx.table(task, "train", "X_C", "C")
    from . import labels as L
    agree = []
    if task in GROUND_TASKS:
        pairs = [(x["gold"], x["pred"]) for x in tab]
        fp = sum(p and not g for g, p in pairs); fn = sum(g and not p for g, p in pairs)
        pos = "Grounded" if task == T["a2"] else "Covered"
        agree.append(f"{len(pairs) - fp - fn} of {len(pairs)} decisions match; the annotator said {pos} where humans "
                     f"did not {fp} times and missed {pos} {fn} times (F1 {L.metric(task, pairs):.3f}).")
    else:
        pairs = [(x["gold"], x["pred"]) for x in tab if x["gold"] is not None]
        hi = sum(p > g for g, p in pairs); lo = sum(p < g for g, p in pairs)
        off2 = sum(abs(p - g) >= 2 for g, p in pairs)
        agree.append(f"{len(pairs) - hi - lo} of {len(pairs)} ratings match the human median; the annotator was higher "
                     f"{hi} times and lower {lo} times; {off2} ratings were off by 2 or more.")
    rl = []
    for rid, txt in mdbook.rules(task):
        d = counts.get(rid)
        if d:
            rl.append(f'- "{_opening(task, rid)}": fixed {d["fixes"]}, broke {d["breaks"]}, moved between two wrong '
                      f'labels {d["moved"]} (changes toward {"the positive label" if task in GROUND_TASKS else "higher scores"} '
                      f'{d["up"]}, toward {"the negative label" if task in GROUND_TASKS else "lower scores"} {d["down"]})')
        else:
            rl.append(f'- "{_opening(task, rid)}": no reproducible effect found')
    stable = [r for r in rows if r["stable"]]
    many = sum(len(r["necessary"]) >= 3 for r in stable)
    if stable:
        rl.append(f"Of {len(stable)} reproducible label changes, {sum(len(r['necessary']) == 1 for r in stable)} were "
                  f"undone by removing exactly one rule, and {many} were undone by removing any one of three or more "
                  f"different rules (such labels flip under small prompt changes rather than being decided by one rule). "
                  f"Repeating the same request changed {len(rows) - len(stable)} of {len(rows)} changed labels.")
    guide = render.GUIDE_HEAD + "\n\n" + "\n".join(f"- {t}" for t in mdbook.texts(task))
    return PROMPT.format(instructions=render.instructions(task), guide=guide, overall="\n".join(agree),
                         rules="\n".join(rl), broken=_block(broken[:MAX_BROKEN], by_call, "Broken"),
                         wrong=_block(wrong[:MAX_WRONG], by_call, "Still wrong"),
                         unstable=_block(unstable[:MAX_UNSTABLE], by_call, "Unstable"))


def write(task):
    p = build_prompt(task)
    confx.NOTES.mkdir(parents=True, exist_ok=True)
    (confx.NOTES / f"{task}.prompt.txt").write_text(p, encoding="utf-8")
    content, meta = llm.chat([{"role": "user", "content": p}], GENERATOR, f"cx/notes/{task}")
    obj = llm.parse_json(content)
    ws = [str(w).strip() for w in obj.get("weak_spots", []) if str(w).strip()]
    if not 3 <= len(ws) <= 6:
        raise SystemExit(f"{task}: {len(ws)} weak spots")
    (confx.NOTES / f"{task}.json").write_text(json.dumps({"weak_spots": ws}, indent=1, ensure_ascii=False))
    return ws
