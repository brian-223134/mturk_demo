"""Confidence study with the reference markdown skillbooks (PLAN_confidence.md).

Conditions (run name X_<cond>; labels in runs/labels/X_<cond>/<task>_<split>.jsonl, same layout as label.py):

  A      no skillbook, no confidence asked            (= the reference w/o. prompt; the main w/o. run is "noskill")
  C      markdown skillbook, no confidence asked      (= the reference w. Skillbook prompt, character for character)
  B5     no skillbook, generic 1-5 confidence         Bbin  ... generic true/false
  D5     markdown skillbook, generic 1-5              Dbin  ... generic true/false
  E5     markdown skillbook, rubric + case notes 1-5  Ebin  ... rubric + case notes true/false
  R5     markdown skillbook, rubric only 1-5          (train ablation: the rubric without the case notes)

The w/o. condition (no skillbook) never sees anything derived from train: B uses only the generic text.
Confidence is asked in the same call as the label. The label key comes first in the JSON, then its confidence.
Token logprob confidence is read from every run with confidence.dists, so each run also gives a logprob baseline
on exactly the same labels.
"""
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor

from . import confidence as CF
from . import labels as L
from . import llm, mdbook, render
from .common import GROUND_TASKS, LABELER, read_jsonl, RUNS, T, TASKS, units, write_jsonl

POOL = threading.BoundedSemaphore(48)
OUT = RUNS / "confx"
NOTES = OUT / "notes"            # case notes per task (written in the notes step, then frozen)

CONDS = {
    "A": (False, None), "C": (True, None), "B5": (False, "gen5"), "Bbin": (False, "genbin"),
    "D5": (True, "gen5"), "Dbin": (True, "genbin"),
    "E5": (True, "case5"), "Ebin": (True, "casebin"), "R5": (True, "rub5"),
}

########## confidence text (fixed before the pilot; see CONF_DEFS.md) ##########

GEN5 = ("For every label you give, also rate your confidence that experienced human annotators would give the same "
        "label, on a 1-5 scale: 1 = very unsure, 2 = unsure, 3 = moderately sure, 4 = sure, 5 = very sure.")
GENBIN = ("For every label you give, also say whether you are confident that experienced human annotators would give "
          "the same label: true = confident, false = not confident.")
RUBRIC5 = """For every label you give, also rate your confidence that experienced human annotators would give the same label. Decide the label first. Then pick the level that describes how the label was decided:
5 - The label follows from explicit content in the item under the instructions alone, or one guide rule's condition is met in its own words. No interpretation is needed.
4 - One instruction or guide rule decides the label, but applying it needs one small interpretive step.
3 - The label needs judgment beyond the wording of the instructions and the guide, and an adjacent label would also be defensible.
2 - Applicable rules point to different labels, or the item matches a known weak spot listed below.
1 - Neither the instructions nor the guide decides the label; the label is a guess.
Levels 5 and 4 mean the evidence decides the label. Levels 3 to 1 mean your own judgment decides it."""
RUBRICBIN = """For every label you give, also say whether you are confident that experienced human annotators would give the same label. Decide the label first. Then answer:
true (confident) - The label follows from explicit content in the item, or one instruction or guide rule decides it with at most one small interpretive step; no applicable rules point to different labels, the item does not match a known weak spot listed below, and an adjacent label is not equally defensible.
false (not confident) - Any other case: the label needs your own judgment beyond the wording, applicable rules conflict, the item matches a known weak spot, or an adjacent label is equally defensible."""
LIST_NOTE = {T["a2"]: "Give a confidence for every Atomic Fact, whether or not you list it as Grounded.",
             T["a3"]: "Give a confidence for every Subquery, whether or not you list it as Covered."}


def notes(task):
    p = NOTES / f"{task}.json"
    return json.loads(p.read_text())["weak_spots"] if p.exists() else None


def conf_section(task, kind):
    if kind in ("gen5", "genbin"):
        text = GEN5 if kind == "gen5" else GENBIN
    else:
        text = RUBRICBIN if kind == "casebin" else RUBRIC5
        if kind != "rub5":
            ws = notes(task)
            if ws is None:
                raise SystemExit(f"no case notes for {task}: run the notes step first")
            text += ("\n\nKnown weak spots for this task, found by checking earlier labels against human annotators:\n"
                     + "\n".join(f"- {w}" for w in ws))
        else:
            text = text.replace(", or the item matches a known weak spot listed below", "")
    if task in LIST_NOTE:
        text += "\n" + LIST_NOTE[task]
    return text


def out_schema(call, kind):
    binary = kind.endswith("bin")
    cval = "true or false" if binary else "integer 1-5"
    ckey = "confident" if binary else "confidence"
    if call.task in LIST_NOTE:
        (k, v), = call.schema.items()
        what = "Atomic Fact" if call.task == T["a2"] else "Subquery"
        return {k: v, ckey: f"object mapping every {what} name to {cval}"}
    if call.task == T["a1"]:
        return {**call.schema, ckey: cval}
    out = {}
    for d, v in call.schema.items():
        out[d] = v
        out[f"{d}_{ckey}"] = cval
    return out


def prompt(call, rules, kind):
    if kind is None:
        return render.prompt(call, rules)
    parts = ["# Task instructions\n" + render.instructions(call.task)]
    if rules is not None:
        parts.append("# Annotation guide\n" + render.GUIDE_HEAD + ("\n\n" + "\n".join(f"- {r}" for r in rules) if rules else ""))
    parts.append("# Confidence\n" + conf_section(call.task, kind))
    parts.append("# Item\n" + call.item)
    parts.append("# Required output (JSON)\n" + json.dumps(out_schema(call, kind), ensure_ascii=False))
    return "\n\n".join(parts)


########## parsing verbal confidence ##########

def _cv(v, binary):
    if binary:
        if isinstance(v, bool):
            return 1.0 if v else 0.0
        s = str(v).strip().lower()
        return 1.0 if s in ("true", "confident", "yes") else 0.0 if s in ("false", "not confident", "no") else None
    try:
        g = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    return (g - 1) / 4 if 1 <= g <= 5 else None


def _loose(raw, name):
    """Value after a name in a broken JSON reply, e.g. '"Core subquery1}: 5' -> '5'."""
    import re
    m = re.search(re.escape(name) + r'(?!\d)\W{0,4}:\s*"?(true|false|\d)', raw, re.I)
    return m.group(1) if m else None


def verbal(call, unit, raw, kind):
    """-> list aligned with confidence.unit_keys: 0-1 value or None (missing)."""
    if not raw or kind is None:
        return [None] * len(CF.unit_keys(call, unit))
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except ValueError:
        return [None] * len(CF.unit_keys(call, unit))
    binary = kind.endswith("bin")
    ckey = "confident" if binary else "confidence"
    if call.task in LIST_NOTE:
        names = L._names(call, unit)
        m = obj.get(ckey)
        if not isinstance(m, dict) and isinstance(obj, dict):
            m = {k: v for k, v in obj.items() if L._norm(k) in {L._norm(n) for n in names}}   # unwrapped mapping
        m = {L._norm(k): v for k, v in m.items()} if isinstance(m, dict) else {}
        out = [_cv(m.get(L._norm(n)), binary) for n in names]
        return [v if v is not None else _cv(_loose(raw, n), binary) for v, n in zip(out, names)]
    if call.task == T["a1"]:
        return [_cv(obj.get(ckey), binary)]
    return [_cv(obj.get(f"{d}_{ckey}"), binary) for d in call.schema]


########## labeling ##########

def rules_for(task, book, drop=(), only=None):
    return mdbook.texts(task, drop=drop, only=only) if book else None


def label_calls(task, split, cond, name=None, calls=None, drop=(), only=None, fresh=None, workers=24):
    """Label calls (all calls of the split by default). Writes runs/labels/<name>/<task>_<split>.jsonl."""
    book, kind = CONDS[cond]
    name = name or f"X_{cond}"
    tag = f"cx/{name}/{task}/{split}"
    settings = {**LABELER, **({"user": fresh} if fresh else {})}
    todo = calls if calls is not None else [(c, u) for u in units(task, split) for c in render.calls(task, u)]
    rules = rules_for(task, book, drop, only)

    def one(cu):
        c, u = cu
        text = prompt(c, rules, kind)
        try:
            with POOL:
                content, meta = llm.chat([{"role": "user", "content": text}], settings, tag)
        except llm.BudgetExceeded:
            raise
        except llm.LLMError as e:
            content, meta = "", {"cached": False, "usage": None, "logprobs": None}
            print(f"  ! {c.call_id}: {e}", flush=True)
        pred, err = L.parse(c, u, content) if content else (None, "call failed")
        return {"call_id": c.call_id, "unit_id": c.unit_id, "key": c.key, "pred": pred, "error": err, "raw": content,
                "cached": meta.get("cached"), "usage": meta.get("usage"), "logprobs": meta.get("logprobs")}

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, todo))
    path = RUNS / "labels" / name / f"{task}_{split}.jsonl"
    write_jsonl(path, [{k: v for k, v in r.items() if k != "logprobs"} for r in res])
    write_jsonl(path.with_suffix(".logprobs.jsonl"), [{"call_id": r["call_id"], "logprobs": r["logprobs"]} for r in res])
    bad = sum(1 for r in res if r["error"])
    print(f"{name} {task} {split}: {len(res)} calls, {bad} with parse errors", flush=True)
    return res


########## per scoring unit table ##########

def table(task, split, name, cond, gold_units=None, partial=False):
    """-> [{uid, call_id, i, key, pred, gold, lp, vb}] for every scoring unit of the split
    (partial=True: only the calls the run has, for reruns and ablations of a few calls).
    lp = logprob confidence of the given label; vb = verbal confidence (0-1) or None.
    gold_units: units with labels (the test-label folder for test)."""
    kind = CONDS[cond][1]
    rows, lps = CF._load(name, task, split)
    gu = {u["id"]: u for u in (gold_units or units(task, split))}
    out = []
    for u in units(task, split):
        g_u = gu.get(u["id"], u)
        for c in render.calls(task, u):
            r, lp = rows.get(c.call_id), lps.get(c.call_id)
            if partial and r is None:
                continue
            ds = CF.dists(c, u, r, lp)
            pv = CF.pred_values(c, u, r["pred"] if r else None)
            vb = verbal(c, u, r["raw"] if r else "", kind)
            gold = CF.golds(c, g_u) if "labels" in g_u else [None] * len(pv)
            for i, (d, p, k, g, v) in enumerate(zip(ds, pv, CF.unit_keys(c, u), gold, vb)):
                out.append({"uid": u["id"], "call_id": c.call_id, "i": i, "key": list(k), "pred": p, "gold": g,
                            "lp": (d or {}).get(p, 0.0) if d else 0.0, "vb": v})
    return out


def cost(prefix="cx/"):
    return llm.spent(prefix)


########## command line ##########

def main():
    import argparse
    ap = argparse.ArgumentParser(prog="python -m sb.confx")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("label")
    p.add_argument("--cond", required=True, choices=list(CONDS)); p.add_argument("--split", default="train")
    p.add_argument("--tasks", nargs="*", default=TASKS)
    p = sp.add_parser("case"); p.add_argument("step", choices=["run", "only", "summary"])
    p.add_argument("--tasks", nargs="*", default=TASKS)
    p = sp.add_parser("conf")
    p.add_argument("--cond", required=True, choices=[c for c in CONDS if CONDS[c][1]]); p.add_argument("--split", default="train")
    p.add_argument("--tasks", nargs="*", default=TASKS)
    p = sp.add_parser("notes"); p.add_argument("--tasks", nargs="*", default=TASKS)
    p = sp.add_parser("cost")
    a = ap.parse_args()
    if a.cmd == "label":
        for t in a.tasks:
            label_calls(t, a.split, a.cond)
        print(f"spent in this study so far: ${cost():.3f}")
    elif a.cmd == "case":
        from . import mdcase
        if a.step == "summary":
            print(json.dumps(mdcase.summary(a.tasks), indent=1, default=str))
        else:
            for t in a.tasks:
                (mdcase.run if a.step == "run" else mdcase.run_only)(t)
        print(f"spent in this study so far: ${cost():.3f}")
    elif a.cmd == "conf":
        for t in a.tasks:
            conf_calls(t, a.split, a.cond)
        print(f"spent in this study so far: ${cost():.3f}")
    elif a.cmd == "notes":
        from . import mdnotes
        for t in a.tasks:
            if (NOTES / f"{t}.json").exists():
                print(f"{t}: notes exist (frozen), skipped"); continue
            print(f"== {t}"); print("\n".join(f"- {w}" for w in mdnotes.write(t)))
        print(f"spent in this study so far: ${cost():.3f}")
    elif a.cmd == "cost":
        print(f"${cost():.3f}")



def metric(task, tab):
    pairs = [(x["gold"], x["pred"]) for x in tab if x["gold"] is not None]
    return L.metric(task, pairs)


def changes(task, split="train", a="noskill", b="X_C", gold_units=None):
    """Scoring units of run a vs run b: group fixed / broken / moved (both wrong, label changed) / same_ok / same_bad."""
    ta = {(x["call_id"], x["i"]): x for x in table(task, split, a, "C", gold_units)}
    out = []
    for x in table(task, split, b, "C", gold_units):
        y = ta[(x["call_id"], x["i"])]
        if x["gold"] is None:
            continue
        ok_a, ok_b = y["pred"] == x["gold"], x["pred"] == x["gold"]
        grp = ("fixed" if ok_b and not ok_a else "broken" if ok_a and not ok_b else
               "same_ok" if ok_a and ok_b else "same_bad" if y["pred"] == x["pred"] else "moved")
        out.append({**x, "pred_a": y["pred"], "lp_a": y["lp"], "group": grp})
    return out


########## two-turn confidence (adopted after the pilot; CONF_DEFS.md change log) ##########
# Turn 1 = the unchanged labeling prompt and its saved answer (labels fixed: "noskill" for w/o., X_C for w.).
# Turn 2 = the confidence section for those labels. Runs are named Y_<cond>.

def label_source(cond):
    return "X_C" if CONDS[cond][0] else "noskill"


def conf_text2(task, kind):
    text = conf_section(task, kind)
    if task in LIST_NOTE:
        text = text[: -len("\n" + LIST_NOTE[task])]
    text = (text.replace("For every label you give, also rate your confidence", "For every label you gave above, rate your confidence")
                .replace("For every label you give, also say whether", "For every label you gave above, say whether")
                .replace("Decide the label first. Then pick the level", "Pick the level")
                .replace("Decide the label first. Then answer:", "Answer:"))
    return text


def turn2(call, unit, pred, kind):
    binary = kind.endswith("bin")
    cval = "true or false" if binary else "integer 1-5"
    ckey = "confident" if binary else "confidence"
    parts = ["# Confidence\n" + conf_text2(call.task, kind)]
    if call.task in LIST_NOTE:
        pos = "Grounded" if call.task == T["a2"] else "Covered"
        what = "Atomic Fact" if call.task == T["a2"] else "Subquery"
        sel = set(pred or [])
        lines = [f"- [{n}] {pos if n in sel else 'Not ' + pos.lower()}" for n in L._names(call, unit)]
        parts.append("# Your decisions\n" + "\n".join(lines))
        schema = {ckey: f"object mapping every {what} name to {cval}: your confidence in the decision listed for it"}
    elif call.task == T["a1"]:
        schema = {ckey: cval}
    else:
        schema = {f"{d}_{ckey}": cval for d in call.schema}
    parts.append("# Required output (JSON)\n" + json.dumps(schema, ensure_ascii=False))
    return "\n\n".join(parts)


def conf_calls(task, split, cond, workers=24, calls=None):
    book, kind = CONDS[cond]
    src = label_source(cond)
    name = f"Y_{cond}"
    tag = f"cx/{name}/{task}/{split}"
    rows = {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / src / f"{task}_{split}.jsonl")}
    rules = rules_for(task, book)
    todo = calls if calls is not None else [(c, u) for u in units(task, split) for c in render.calls(task, u)]

    def one(cu):
        c, u = cu
        r = rows.get(c.call_id)
        if not r or not r.get("raw") or r.get("pred") is None:
            return {"call_id": c.call_id, "raw": "", "error": "no label"}
        msgs = [{"role": "user", "content": prompt(c, rules, None)}, {"role": "assistant", "content": r["raw"]},
                {"role": "user", "content": turn2(c, u, r["pred"], kind)}]
        try:
            with POOL:
                content, meta = llm.chat(msgs, LABELER, tag)
        except llm.BudgetExceeded:
            raise
        except llm.LLMError as e:
            print(f"  ! {c.call_id}: {e}", flush=True)
            return {"call_id": c.call_id, "raw": "", "error": str(e)[:200]}
        return {"call_id": c.call_id, "raw": content, "error": None}

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, todo))
    write_jsonl(RUNS / "labels" / name / f"{task}_{split}.jsonl", res)
    print(f"{name} {task} {split}: {len(res)} calls, {sum(1 for r in res if r['error'])} errors", flush=True)
    return res


def table2(task, split, cond, gold_units=None):
    """Like table(), with labels and logprob from the label source and verbal confidence from the Y_ run."""
    kind = CONDS[cond][1]
    base = table(task, split, label_source(cond), "C", gold_units)
    ys = {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / f"Y_{cond}" / f"{task}_{split}.jsonl")}
    by_call = {c.call_id: (c, u) for u in units(task, split) for c in render.calls(task, u)}
    cache = {}
    for x in base:
        if x["call_id"] not in cache:
            c, u = by_call[x["call_id"]]
            y = ys.get(x["call_id"])
            raw = y["raw"] if y else ""
            if raw and c.task in LIST_NOTE:          # turn-2 JSON has only the confidence key
                cache[x["call_id"]] = verbal(c, u, raw, kind)
            else:
                cache[x["call_id"]] = verbal(c, u, raw, kind)
        x["vb"] = cache[x["call_id"]][x["i"]]
    return base


if __name__ == "__main__":
    main()
