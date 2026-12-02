"""Train case study for the reference markdown skillbook: which rule changed which label, and was it reproducible.

Scoring units where w/o. (noskill) and w. (X_C) differ on train ("changed": fixed / broken / moved):
  rerun   both prompts again with a fresh key ("user": "rerun1")  -> is the change reproducible?
  drop    w. prompt without rule Mk, for every rule                -> which rules are necessary for the change?
  only    guide with just rule Mk, for each necessary rule          -> is that rule sufficient?
Unchanged units: a 20% sample of calls is rerun with the w. prompt, to see how often unchanged labels wobble.

Types per changed unit:
  unstable   the w. or the w/o. label changes on rerun
  single     exactly one rule is necessary
  several    two or more rules are necessary
  overlap    no single rule is necessary (dropping any one keeps the change)
Rule effects (reproducible units only): FIXES(rule, unit) for fixed units where the rule is necessary; BREAKS for
broken ones. Output: runs/confx/case/<task>.jsonl (one row per changed unit) and rules.json (counts per rule).
"""
import json
import random
from collections import Counter

from . import confx, mdbook, render
from .common import GROUND_TASKS, TASKS, units, write_jsonl

CASE = confx.OUT / "case"
FRESH = "rerun1"
SAMPLE = 0.2


def _calls(task, ids):
    return [(c, u) for u in units(task, "train") for c in render.calls(task, u) if c.call_id in ids]


def plan(task):
    ch = confx.changes(task)
    ids = {x["call_id"] for x in ch if x["group"] in ("fixed", "broken", "moved")}
    rest = sorted({x["call_id"] for x in ch} - ids)
    random.Random(7).shuffle(rest)
    return ch, ids, set(rest[:round(SAMPLE * len(rest))])


def run(task):
    ch, ids, sample = plan(task)
    calls = _calls(task, ids)
    confx.label_calls(task, "train", "C", name="X_C_rerun", calls=_calls(task, ids | sample), fresh=FRESH)
    confx.label_calls(task, "train", "A", name="X_A_rerun", calls=calls, fresh=FRESH)
    for rid, _ in mdbook.rules(task):
        confx.label_calls(task, "train", "C", name=f"X_C_drop_{rid}", calls=calls, drop=(rid,))


def _tab(task, name):
    from .common import RUNS
    if not (RUNS / "labels" / name / f"{task}_train.jsonl").exists():
        return {}
    return {(x["call_id"], x["i"]): x["pred"] for x in confx.table(task, "train", name, "C", partial=True)}


def run_only(task):
    """Sufficiency: for each rule necessary somewhere, the calls where it is necessary, with that rule alone."""
    need = {}
    for row in classify(task, write=False):
        for rid in row["necessary"]:
            need.setdefault(rid, set()).add(row["call_id"])
    for rid, ids in need.items():
        confx.label_calls(task, "train", "C", name=f"X_C_only_{rid}", calls=_calls(task, ids), only=(rid,))


def classify(task, write=True):
    ch, ids, sample = plan(task)
    rr_c, rr_a = _tab(task, "X_C_rerun"), _tab(task, "X_A_rerun")
    rules = [r for r, _ in mdbook.rules(task)]
    drop = {r: _tab(task, f"X_C_drop_{r}") for r in rules}
    only = {r: _tab(task, f"X_C_only_{r}") for r in rules}
    out = []
    for x in ch:
        k = (x["call_id"], x["i"])
        if x["group"] not in ("fixed", "broken", "moved"):
            continue
        stable = rr_c.get(k) == x["pred"] and rr_a.get(k) == x["pred_a"]
        necessary = [r for r in rules if k in drop[r] and drop[r][k] != x["pred"]]
        typ = ("unstable" if not stable else "single" if len(necessary) == 1 else
               "several" if necessary else "overlap")
        out.append({"task": task, "uid": x["uid"], "call_id": x["call_id"], "i": x["i"], "key": x["key"],
                    "group": x["group"], "gold": x["gold"], "wo": x["pred_a"], "w": x["pred"],
                    "w_rerun": rr_c.get(k), "wo_rerun": rr_a.get(k), "stable": stable, "type": typ,
                    "necessary": necessary, "without": {r: drop[r].get(k) for r in necessary},
                    "only": {r: only[r].get(k) for r in necessary if k in only[r]},
                    "sufficient": [r for r in necessary if only[r].get(k) == x["pred"]]})
    if write:
        write_jsonl(CASE / f"{task}.jsonl", out)
    return out


def unchanged_wobble(task):
    """Share of unchanged scoring units (sampled calls) whose w. label changes on rerun, by group."""
    ch, ids, sample = plan(task)
    rr = _tab(task, "X_C_rerun")
    c = Counter()
    for x in ch:
        if x["call_id"] in sample and x["group"] in ("same_ok", "same_bad"):
            c[(x["group"], rr.get((x["call_id"], x["i"])) == x["pred"])] += 1
    return {g: (c[(g, False)], c[(g, False)] + c[(g, True)]) for g in ("same_ok", "same_bad")}


def rule_counts(rows):
    out = {}
    for r in rows:
        if not r["stable"]:
            continue
        for rid in r["necessary"]:
            d = out.setdefault(rid, {"fixes": 0, "breaks": 0, "moved": 0, "up": 0, "down": 0, "sufficient": 0})
            d[{"fixed": "fixes", "broken": "breaks", "moved": "moved"}[r["group"]]] += 1
            d["sufficient"] += rid in r["sufficient"]
            if r["task"] not in GROUND_TASKS:
                d["up" if r["w"] > r["wo"] else "down"] += 1
            else:
                d["up" if r["w"] and not r["wo"] else "down"] += 1     # up = toward the positive label
    return out


def summary(tasks=TASKS):
    res = {}
    for t in tasks:
        rows = classify(t)
        res[t] = {"types": Counter(f"{r['group']}/{r['type']}" for r in rows), "rules": rule_counts(rows),
                  "wobble_unchanged": unchanged_wobble(t), "n_changed": len(rows)}
    (CASE / "rules.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    return res
