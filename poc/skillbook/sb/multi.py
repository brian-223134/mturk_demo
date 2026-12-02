"""Three-model confidence PoC (feedback 2026-12-01).

Each model runs the same two turns as the primary labeler's E5 study, character for character:
  turn 1 = markdown skillbook labeling prompt (condition C)      -> runs/labels/M_<key>_C/<task>_<split>.jsonl
  turn 2 = rubric + case notes 1-5 confidence for those labels (E5) -> runs/labels/M_<key>_E5/<task>_<split>.jsonl
The primary labeler's runs are the existing X_C / Y_E5. Only the model and provider settings change.

Routing rule from the feedback: a scoring unit stays with the AI only when all three models give confidence 5;
everything else goes to a person. The AI label kept is the primary labeler's (the existing pipeline label), and the
majority label of the three is reported beside it.

  ./run_multi_env.sh probe                 # one call per model and turn: reasoning off? logprobs back? cost
  ./run_multi_env.sh run --split test      # both models, all 7 tasks
  PYTHONPATH=. .venv/bin/python -m sb.multi summary   # no API calls
"""
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import confx, llm, render
from . import labels as L
from .common import DS_A, DS_B, GROUND_TASKS, LABELERS, PRIMARY, read_jsonl, RUNS, T, TASKS, units, write_jsonl

MODELS = {k: v for k, v in LABELERS.items() if k != PRIMARY}     # the two other labelers (models.local.json)
KEYS = list(LABELERS)                   # KEYS[0] = PRIMARY (existing X_C / Y_E5)
OUT = RUNS / "multi"


def run_names(key):
    return ("X_C", "Y_E5") if key == PRIMARY else (f"M_{key}_C", f"M_{key}_E5")


########## API runs ##########

def label(task, split, key, workers=24, calls=None):
    settings, (name, _) = MODELS[key], run_names(key)
    tag = f"mx/{name}/{task}/{split}"
    rules = confx.rules_for(task, True)
    todo = calls if calls is not None else [(c, u) for u in units(task, split) for c in render.calls(task, u)]

    def one(cu):
        c, u = cu
        try:
            with confx.POOL:
                content, meta = llm.chat([{"role": "user", "content": confx.prompt(c, rules, None)}], settings, tag)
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
    if calls is None:
        path = RUNS / "labels" / name / f"{task}_{split}.jsonl"
        write_jsonl(path, [{k: v for k, v in r.items() if k != "logprobs"} for r in res])
        write_jsonl(path.with_suffix(".logprobs.jsonl"), [{"call_id": r["call_id"], "logprobs": r["logprobs"]} for r in res])
    print(f"{name} {task} {split}: {len(res)} calls, {sum(1 for r in res if r['error'])} parse errors", flush=True)
    return res


def conf(task, split, key, workers=24, calls=None, label_rows=None):
    settings, (src, name) = MODELS[key], run_names(key)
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
                {"role": "user", "content": confx.turn2(c, u, r["pred"], "case5")}]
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


def probe():
    """One call per model and turn on two tasks (one from each dataset): does reasoning stay off, do logprobs come back."""
    out = {}
    for key in MODELS:
        for task in (T["a1"], T["b1"]):
            u = units(task, "train")[0]
            c = render.calls(task, u)[0]
            r1 = label(task, "train", key, calls=[(c, u)])[0]
            r2 = conf(task, "train", key, calls=[(c, u)], label_rows={c.call_id: r1})[0]
            u1, u2 = r1.get("usage") or {}, r2.get("usage") or {}
            out[f"{key}/{task}"] = {
                "label_raw": r1["raw"][:300], "pred": r1["pred"], "parse_error": r1["error"],
                "label_reasoning_tokens": u1.get("reasoning_tokens"), "label_completion_tokens": u1.get("completion_tokens"),
                "label_logprob_tokens": len(r1.get("logprobs") or []),
                "label_top_logprobs": len(((r1.get("logprobs") or [{}])[0] or {}).get("top_logprobs") or []),
                "conf_raw": r2["raw"][:200], "conf_reasoning_tokens": u2.get("reasoning_tokens"),
                "cost": (u1.get("cost") or 0) + (u2.get("cost") or 0)}
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return out


########## scoring (no API calls) ##########

def unit_table(task, split, key):
    """-> {(call_id, i): {pred, gold, lp, vb}} for one model, gold-labeled units only."""
    from .confan import gold_units
    gold = gold_units(task, split)
    lab, cf = run_names(key)
    base = confx.table(task, split, lab, "C", gold)
    ys = {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / cf / f"{task}_{split}.jsonl")}
    by_call = {c.call_id: (c, u) for u in units(task, split) for c in render.calls(task, u)}
    vb = {}
    out = {}
    for x in base:
        if x["gold"] is None:
            continue
        cid = x["call_id"]
        if cid not in vb:
            c, u = by_call[cid]
            y = ys.get(cid)
            vb[cid] = confx.verbal(c, u, y["raw"] if y else "", "case5")
        v = vb[cid][x["i"]]
        out[(cid, x["i"])] = {"pred": x["pred"], "gold": x["gold"], "lp": x["lp"],
                              "grade": None if v is None else int(round(v * 4 + 1))}
    return out


def majority(preds):
    """Most common label among the models; a tie (all different) falls back to the first (primary)."""
    (top, n), = Counter(map(json.dumps, preds)).most_common(1)
    return json.loads(top) if n >= 2 else preds[0]


def route(grades, rule="all5"):
    """True = the AI keeps the unit. all5: every model gave 5. p4 / p5: the primary labeler alone at tau 4 / 5."""
    if rule == "all5":
        return all(g == 5 for g in grades)
    tau = int(rule[1:])
    return grades[0] is not None and grades[0] >= tau


def cells(rows, rule, label="primary"):
    """2x2 counts. rows: list of {"preds": [...], "grades": [...], "gold": g}."""
    c = {"tk": 0, "ts": 0, "fs": 0, "fk": 0}
    for r in rows:
        pred = r["preds"][0] if label == "primary" else majority(r["preds"])
        ok = pred == r["gold"]
        keep = route(r["grades"], rule)
        c[("t" if ok else "f") + ("k" if keep else "s")] += 1
    return c


def joined(task, split):
    tabs = {k: unit_table(task, split, k) for k in KEYS}
    rows = []
    for uid, d in tabs[PRIMARY].items():
        rows.append({"preds": [tabs[k][uid]["pred"] if uid in tabs[k] else None for k in KEYS],
                     "grades": [tabs[k][uid]["grade"] if uid in tabs[k] else None for k in KEYS],
                     "gold": d["gold"]})
    return rows


def summary(split="test"):
    res = {}
    for t in TASKS:
        rows = joined(t, split)
        n = len(rows)
        acc = {k: sum(r["preds"][i] == r["gold"] for r in rows) / n for i, k in enumerate(KEYS)}
        grade5 = {k: sum(r["grades"][i] == 5 for r in rows) / n for i, k in enumerate(KEYS)}
        missing = {k: sum(r["grades"][i] is None for r in rows) for i, k in enumerate(KEYS)}
        agree = sum(len(set(map(json.dumps, r["preds"]))) == 1 for r in rows) / n
        kept_agree = [len(set(map(json.dumps, r["preds"]))) == 1 for r in rows if route(r["grades"], "all5")]
        res[t] = {"dataset": DS_A["name"] if t in GROUND_TASKS else DS_B["name"], "n": n, "acc": acc, "grade5": grade5,
                  "missing_grade": missing, "label_agree_all": agree,
                  "kept_label_agree": (sum(kept_agree) / len(kept_agree)) if kept_agree else None,
                  "all5": cells(rows, "all5"), "all5_majority": cells(rows, "all5", "majority"),
                  "p4": cells(rows, "p4"), "p5": cells(rows, "p5")}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"summary_{split}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps(res, indent=1, ensure_ascii=False))
    return res


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="python -m sb.multi")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("probe")
    p = sp.add_parser("run"); p.add_argument("--split", default="test")
    p.add_argument("--models", nargs="*", default=list(MODELS)); p.add_argument("--tasks", nargs="*", default=TASKS)
    p = sp.add_parser("summary"); p.add_argument("--split", default="test")
    a = ap.parse_args()
    if a.cmd == "probe":
        probe()
    elif a.cmd == "run":
        for k in a.models:
            for t in a.tasks:
                label(t, a.split, k)
                conf(t, a.split, k)
        print(f"spent in this PoC so far: ${llm.spent('mx/'):.3f}")
    else:
        summary(a.split)


if __name__ == "__main__":
    main()
