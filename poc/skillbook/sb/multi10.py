"""Three-model confidence PoC on a 1-10 scale (CONFIDENCE_1to10_PROPOSAL.md at the repo root, 2026-12-01).

Turn 1 (labels) is unchanged and reused: X_C for the primary labeler, M_<key>_C for the other two (train labels
are made here when missing). Turn 2 asks the 1-10 rubric + the frozen case notes -> runs/labels/Y_E10 (primary)
and runs/labels/M_<key>_E10.

Decisions (user, 12-01): target leak rate < 1%, one tau for every task, dataset B gold = majority of the three
workers, median when all three differ (identical to the stored median for every item: all items have 3 ratings).
Rule: the AI keeps a unit only when all three models give >= tau. tau is chosen on train: the lowest tau whose
train leak rate is < 1% in every task (a task where the AI keeps nothing passes). Test is scored once.

  ./run_multi10_env.sh run --split train    # then --split test, after tau is fixed
  PYTHONPATH=. .venv/bin/python -m sb.multi10 summary     # no API calls
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import confx, llm, multi, render
from . import labels as L
from .common import DS_A, DS_B, GROUND_TASKS, LABELERS, PRIMARY, read_jsonl, RUNS, T, TASKS, units, write_jsonl

KEYS = multi.KEYS                       # labelers in config order, primary first
SETTINGS = LABELERS
OUT = RUNS / "multi"
TARGET = 0.01

RUBRIC10 = """For every label you gave above, rate your confidence that experienced human annotators would give the same label. Pick the level that describes how the label was decided:
10 - Explicit content in the item decides the label under the instructions alone, or one guide rule's condition is met in its own words. You can point to the exact words, and no other label is defensible. A label that says something is absent, not stated or not met is never 10.
9 - Explicit content decides a label that says something is absent, not stated or not met: you checked the whole item, and nothing in it states or implies the opposite.
8 - One instruction or guide rule decides the label with one small interpretive step (a paraphrase, a synonym, a unit, or simple arithmetic), and the same rule clearly rules out the closest other label.
7 - One instruction or guide rule decides the label with one small interpretive step, but only your reading of the rule rules out the closest other label.
6 - The label needs judgment beyond the wording of the instructions and the guide. The closest other label is less defensible, for a reason you could state in one clause.
5 - The label needs judgment beyond the wording, and an adjacent label would be about as defensible.
4 - Applicable rules point to different labels, and you chose by weighing them.
3 - The item matches a known weak spot listed below.
2 - Neither the instructions nor the guide decides the label; the label is a guess between two labels.
1 - The label is a guess among more than two labels.
For a 1-5 score, "the closest other label" means the score one above or one below yours.
Levels 10 to 7 mean the evidence decides the label. Levels 6 to 1 mean your own judgment decides it."""


def run_names(key):
    lab = "X_C" if key == PRIMARY else f"M_{key}_C"
    return lab, ("Y_E10" if key == PRIMARY else f"M_{key}_E10")


########## prompt ##########

def conf_text(task):
    ws = confx.notes(task)
    if ws is None:
        raise SystemExit(f"no case notes for {task}")
    return (RUBRIC10 + "\n\nKnown weak spots for this task, found by checking earlier labels against human annotators:\n"
            + "\n".join(f"- {w}" for w in ws))


def turn2(call, unit, pred, conf=None):
    """Same layout as confx.turn2 (case5), with the 1-10 rubric and 'integer 1-10'. conf: another confidence text than the task's own."""
    cval = "integer 1-10"
    parts = ["# Confidence\n" + (conf or conf_text(call.task))]
    if call.task in confx.LIST_NOTE:
        pos = "Grounded" if call.task == T["a2"] else "Covered"
        what = "Atomic Fact" if call.task == T["a2"] else "Subquery"
        sel = set(pred or [])
        lines = [f"- [{n}] {pos if n in sel else 'Not ' + pos.lower()}" for n in L._names(call, unit)]
        parts.append("# Your decisions\n" + "\n".join(lines))
        schema = {"confidence": f"object mapping every {what} name to {cval}: your confidence in the decision listed for it"}
    elif call.task == T["a1"]:
        schema = {"confidence": cval}
    else:
        schema = {f"{d}_confidence": cval for d in call.schema}
    parts.append("# Required output (JSON)\n" + json.dumps(schema, ensure_ascii=False))
    return "\n\n".join(parts)


########## parsing ##########

def _g(v):
    try:
        g = int(round(float(v)))
    except (TypeError, ValueError):
        return None
    return g if 1 <= g <= 10 else None


def _loose(raw, name):
    """Grade after a name in a broken JSON reply. Reads up to two digits, so '10' is not read as '1'."""
    m = re.search(re.escape(name) + r'(?!\d)\W{0,4}:\s*"?(\d{1,2})(?!\d)', raw, re.I)
    return m.group(1) if m else None


def grades(call, unit, raw):
    """-> list aligned with confidence.unit_keys: integer 1-10 or None."""
    from . import confidence as CF
    n = len(CF.unit_keys(call, unit))
    if not raw:
        return [None] * n
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except ValueError:
        obj = {}
    if call.task in confx.LIST_NOTE:
        names = L._names(call, unit)
        m = obj.get("confidence") if isinstance(obj, dict) else None
        if not isinstance(m, dict) and isinstance(obj, dict):
            m = {k: v for k, v in obj.items() if L._norm(k) in {L._norm(x) for x in names}}
        m = {L._norm(k): v for k, v in m.items()} if isinstance(m, dict) else {}
        out = [_g(m.get(L._norm(x))) for x in names]
        return [v if v is not None else _g(_loose(raw, x)) for v, x in zip(out, names)]
    if call.task == T["a1"]:
        v = _g(obj.get("confidence")) if isinstance(obj, dict) else None
        return [v if v is not None else _g(_loose(raw, "confidence"))]
    keys = [f"{d}_confidence" for d in call.schema]
    out = [_g(obj.get(k)) if isinstance(obj, dict) else None for k in keys]
    return [v if v is not None else _g(_loose(raw, k)) for v, k in zip(out, keys)]


########## API runs ##########

def conf(task, split, key, workers=24, calls=None, label_rows=None):
    settings, (src, name) = SETTINGS[key], run_names(key)
    tag = f"mx/{name}/{task}/{split}"
    rows = label_rows or {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / src / f"{task}_{split}.jsonl")}
    rules = confx.rules_for(task, True)
    todo = calls if calls is not None else [(c, u) for u in units(task, split) for c in render.calls(task, u)]

    def one(cu):
        c, u = cu
        r = rows.get(c.call_id)
        if not r or not r.get("raw") or r.get("pred") is None:
            return {"call_id": c.call_id, "raw": "", "error": "no label"}
        msgs = [{"role": "user", "content": confx.prompt(c, rules, None)}, {"role": "assistant", "content": r["raw"]},
                {"role": "user", "content": turn2(c, u, r["pred"])}]
        try:
            with confx.POOL:
                content, meta = llm.chat(msgs, settings, tag)
        except llm.BudgetExceeded:
            raise
        except llm.LLMError as e:
            print(f"  ! {c.call_id}: {e}", flush=True)
            return {"call_id": c.call_id, "raw": "", "error": str(e)[:200]}
        return {"call_id": c.call_id, "raw": content, "error": None, "usage": meta.get("usage")}

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, todo))
    if calls is None:
        write_jsonl(RUNS / "labels" / name / f"{task}_{split}.jsonl", res)
    print(f"{name} {task} {split}: {len(res)} calls, {sum(1 for r in res if r['error'])} errors", flush=True)
    return res


def run(split, keys=KEYS, tasks=TASKS):
    for k in keys:
        for t in tasks:
            lab, _ = run_names(k)
            if not (RUNS / "labels" / lab / f"{t}_{split}.jsonl").exists():
                multi.label(t, split, k)            # train labels of the other labelers (turn 1, unchanged prompt)
            conf(t, split, k)
    print(f"spent in the multi-model PoC so far: ${llm.spent('mx/'):.3f}")


########## scoring (no API calls) ##########

def unit_table(task, split, key):
    from .confan import gold_units
    lab, cf = run_names(key)
    base = confx.table(task, split, lab, "C", gold_units(task, split))
    ys = {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / cf / f"{task}_{split}.jsonl")}
    by_call = {c.call_id: (c, u) for u in units(task, split) for c in render.calls(task, u)}
    gs, out = {}, {}
    for x in base:
        if x["gold"] is None:
            continue
        cid = x["call_id"]
        if cid not in gs:
            c, u = by_call[cid]
            y = ys.get(cid)
            gs[cid] = grades(c, u, y["raw"] if y else "")
        out[(cid, x["i"])] = {"pred": x["pred"], "gold": x["gold"], "grade": gs[cid][x["i"]]}
    return out


def joined(task, split):
    tabs = {k: unit_table(task, split, k) for k in KEYS}
    return [{"preds": [tabs[k].get(uid, {}).get("pred") for k in KEYS],
             "grades": [tabs[k].get(uid, {}).get("grade") for k in KEYS], "gold": d["gold"]}
            for uid, d in tabs[PRIMARY].items()]


def cells(rows, tau):
    """2x2 at 'all three >= tau'. AI label = the primary labeler's. A missing grade sends the unit to a person."""
    c = {"tk": 0, "ts": 0, "fs": 0, "fk": 0}
    for r in rows:
        ok = r["preds"][0] == r["gold"]
        keep = all(g is not None and g >= tau for g in r["grades"])
        c[("t" if ok else "f") + ("k" if keep else "s")] += 1
    return c


def leak(c):
    kept = c["tk"] + c["fk"]
    return c["fk"] / kept if kept else None


def choose_tau(by_task, target=TARGET):
    """by_task: {task: {tau: cells}}. Lowest tau (sends least) whose leak is < target in every task."""
    for tau in range(1, 11):
        if all((leak(by_task[t][tau]) is None) or leak(by_task[t][tau]) < target for t in by_task):
            return tau
    return None


def summary():
    res = {"target": TARGET}
    for split in ("train", "test"):
        res[split] = {}
        for t in TASKS:
            rows = joined(t, split)
            dist = {k: {g: sum(r["grades"][i] == g for r in rows) for g in list(range(1, 11)) + [None]}
                    for i, k in enumerate(KEYS)}
            res[split][t] = {"dataset": DS_A["name"] if t in GROUND_TASKS else DS_B["name"], "n": len(rows),
                             "acc": sum(r["preds"][0] == r["gold"] for r in rows) / len(rows),
                             "cells": {tau: cells(rows, tau) for tau in range(1, 11)},
                             "grade_dist": {k: {str(g): n for g, n in d.items()} for k, d in dist.items()}}
    res["tau"] = choose_tau({t: d["cells"] for t, d in res["train"].items()})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary10.json").write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str))
    tau = res["tau"]
    print(f"tau chosen on train (leak < {TARGET:.0%} in every task): {tau}")
    for split in ("train", "test"):
        print(f"== {split}")
        for t, d in res[split].items():
            line = f"  {t:22} n={d['n']:6}"
            for x in (7, 8, 9, 10):
                c = d["cells"][x]; lk = leak(c)
                line += f" | >={x}: leak {'-' if lk is None else f'{lk*100:.1f}%'} send {(c['ts']+c['fs'])/d['n']*100:.1f}%"
            print(line)
    return res


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="python -m sb.multi10")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("run"); p.add_argument("--split", required=True)
    p.add_argument("--models", nargs="*", default=KEYS); p.add_argument("--tasks", nargs="*", default=TASKS)
    sp.add_parser("summary")
    a = ap.parse_args()
    if a.cmd == "run":
        run(a.split, a.models, a.tasks)
    else:
        summary()


if __name__ == "__main__":
    main()
