"""E1: re-analysis of the saved three-model runs (no API calls). Report: reports/LLM 라벨 confidence 라우팅 방법론.md.

Inputs: turn-1 labels X_C / M_<key>_C (with logprobs), 1-10 grades Y_E10 / M_<key>_E10 (train and test), the
primary labeler's 1-5 grades Y_E5. The AI label is the primary labeler's.

  A. leak and send rate by the label the AI gave (Grounded vs Not grounded, score 1..5)
  B. co-failure: how often all three models give the same wrong label (beta), the floor no agreement rule removes
  C. combination rules; tau chosen on train (lowest tau with leak < 1% in every task), test scored once
  D. logprob saturation (share of primary labels with p > 0.999) and AUROC of each signal
  E. dataset B gold: majority of the three workers, median when all differ (valid because every dataset B
     scale is monotonic, 1 Very Poor .. 5 Excellent); checks it equals the stored gold, counts no-majority items,
     and compares the AI with a left-out worker on the same footing (alt-test style)

  PYTHONPATH=. .venv/bin/python -m sb.e1        # -> runs/multi/e1.json
"""
import json
from collections import Counter

from . import confx, multi, multi10, render
from .common import PRIMARY, GROUND_TASKS, RATING_TASKS, RUNS, TASKS
from .confan import gold_units

KEYS = multi.KEYS
LABEL_RUN = {k: multi.run_names(k)[0] for k in KEYS}
TARGET = 0.01
CERT_N = 299            # kept units with 0 errors needed for a 95% upper bound below 1% (rule of three, ~3/n)
OUT = RUNS / "multi"


########## data ##########

def rows(task, split):
    """-> [{uid, preds[3], lps[3], g10[3], g5 (primary), gold}] for gold-labeled units."""
    gold = gold_units(task, split)
    lab = {k: {(x["call_id"], x["i"]): x for x in confx.table(task, split, LABEL_RUN[k], "C", gold)} for k in KEYS}
    g10 = {k: multi10.unit_table(task, split, k) for k in KEYS}
    g5 = _primary_grade5(task, split, gold)
    out = []
    for uid, x in lab[PRIMARY].items():
        if x["gold"] is None:
            continue
        out.append({"uid": uid, "gold": x["gold"],
                    "preds": [lab[k].get(uid, {}).get("pred") for k in KEYS],
                    "lps": [lab[k].get(uid, {}).get("lp") for k in KEYS],
                    "g10": [g10[k].get(uid, {}).get("grade") for k in KEYS],
                    "g5": g5.get(uid)})
    return out


def _primary_grade5(task, split, gold):
    t = confx.table2(task, split, "E5", gold)
    return {(x["call_id"], x["i"]): (None if x["vb"] is None else int(round(x["vb"] * 4 + 1))) for x in t}


########## pieces ##########

def ok(r):
    return r["preds"][0] == r["gold"]


def unanimous(r):
    return r["preds"][0] is not None and r["preds"][0] == r["preds"][1] == r["preds"][2]


def cells(rs, keep):
    c = {"tk": 0, "ts": 0, "fs": 0, "fk": 0}
    for r in rs:
        c[("t" if ok(r) else "f") + ("k" if keep(r) else "s")] += 1
    return c


def leak(c):
    k = c["tk"] + c["fk"]
    return c["fk"] / k if k else None


def kept(c):
    return c["tk"] + c["fk"]


def _min(gs):
    return None if any(g is None for g in gs) else min(gs)


def _sum(gs):
    return None if any(g is None for g in gs) else sum(gs)


# rule name -> (tau grid, keep(row, tau)); the AI label is the primary labeler's in every rule
RULES = {
    "p5": ([5], lambda r, t: r["g5"] == 5),
    "all_ge": (range(1, 11), lambda r, t: _min(r["g10"]) is not None and _min(r["g10"]) >= t),
    "unan_all_ge": (range(1, 11), lambda r, t: unanimous(r) and _min(r["g10"]) is not None and _min(r["g10"]) >= t),
    "unan_sum_ge": (range(3, 31), lambda r, t: unanimous(r) and _sum(r["g10"]) is not None and _sum(r["g10"]) >= t),
    # dataset A: keep only Grounded / Covered labels. Tested because most high-grade errors on train were the negative
    # label by count; by rate the positive label is the riskier one in two tasks (see by_label), so this rule loses.
    "unan_all_ge_pos": (range(1, 11), lambda r, t: unanimous(r) and _min(r["g10"]) is not None
                        and _min(r["g10"]) >= t and r["preds"][0] is True),
    # adds the primary label logprob (saturated near 1 for most dataset A labels)
    "unan_all_ge_lp999": (range(1, 11), lambda r, t: unanimous(r) and _min(r["g10"]) is not None
                          and _min(r["g10"]) >= t and (r["lps"][0] or 0) > 0.999),
}
GATE_BASE = "unan_sum_ge"
GATE_MIN_KEPT = 30      # a label class is opened only when train keeps >= 30 of it with leak < 1% (so 0 errors)


def class_gate(data, base=GATE_BASE, min_kept=GATE_MIN_KEPT, target=TARGET):
    """One tau for every task; per task, the AI keeps only the label classes that pass on train at that tau.
    tau = the one that keeps the most train units. -> {tau, open: {task: [classes]}, train/test cells}."""
    grid, keep = RULES[base]
    best = None
    for tau in grid:
        opened, total = {}, 0
        for t, rs in data["train"].items():
            ok_cls = []
            for lab in {json.dumps(r["preds"][0]) for r in rs}:
                c = cells([r for r in rs if json.dumps(r["preds"][0]) == lab], lambda r: keep(r, tau))
                if kept(c) >= min_kept and leak(c) < target:
                    ok_cls.append(lab)
                    total += kept(c)
            opened[t] = sorted(ok_cls)
        if best is None or total > best[2]:
            best = (tau, opened, total)
    tau, opened, _ = best
    gate = lambda t: (lambda r: json.dumps(r["preds"][0]) in opened[t] and keep(r, tau))
    return {"base": base, "tau": tau, "min_kept": min_kept, "open": opened,
            **{s: {t: cells(rs, gate(t)) for t, rs in d.items()} for s, d in data.items()}}


def choose_tau(by_task, grid, target=TARGET):
    for t in grid:
        if all(leak(by_task[k][t]) is None or leak(by_task[k][t]) < target for k in by_task):
            return t
    return None


def by_label(rs, keep):
    """A: per AI label -> n, accuracy, kept, leak under the given rule."""
    out = {}
    for lab in sorted({json.dumps(r["preds"][0]) for r in rs}):
        sub = [r for r in rs if json.dumps(r["preds"][0]) == lab]
        c = cells(sub, keep)
        out[lab] = {"n": len(sub), "acc": sum(map(ok, sub)) / len(sub), "kept": kept(c), "leak": leak(c), "cells": c}
    return out


def cofail(rs):
    """B: shares over all units, and leak of the agreement-only rule (its floor)."""
    n = len(rs)
    same_wrong = [r for r in rs if unanimous(r) and not ok(r)]
    unan = [r for r in rs if unanimous(r)]
    top = [r for r in same_wrong if _min(r["g10"]) == 10]
    return {"n": n, "all_wrong": sum(all(p != r["gold"] for p in r["preds"]) for r in rs) / n,
            "beta_same_wrong": len(same_wrong) / n, "beta_same_wrong_all10": len(top) / n,
            "unanimous": len(unan) / n,
            "leak_unanimous_only": len(same_wrong) / len(unan) if unan else None,
            "leak_unanimous_all10": (len(top) / sum(_min(r["g10"]) == 10 for r in unan))
            if any(_min(r["g10"]) == 10 for r in unan) else None}


def auroc(pairs):
    """pairs: [(correct, score)]; ties count half. None scores rank lowest."""
    pos = [s for y, s in pairs if y]
    neg = [s for y, s in pairs if not y]
    if not pos or not neg:
        return None
    f = lambda s: -1e9 if s is None else s
    import bisect
    ns = sorted(map(f, neg))
    tot = 0.0
    for p in map(f, pos):
        lo, hi = bisect.bisect_left(ns, p), bisect.bisect_right(ns, p)
        tot += lo + 0.5 * (hi - lo)
    return tot / (len(pos) * len(neg))


SIGNALS = {
    "p_lp": lambda r: r["lps"][0],
    "p_g5": lambda r: r["g5"],
    "p_g10": lambda r: r["g10"][0],
    "min_g10": lambda r: _min(r["g10"]),
    "sum_g10": lambda r: _sum(r["g10"]),
    "agree_count": lambda r: sum(p == r["preds"][0] for p in r["preds"]),
    "agree_then_sum_g10": lambda r: sum(p == r["preds"][0] for p in r["preds"]) * 100 + (_sum(r["g10"]) or 0),
}


def signals(rs):
    """D: AUROC of each signal for 'the primary label is correct', and logprob saturation."""
    out = {k: auroc([(ok(r), f(r)) for r in rs]) for k, f in SIGNALS.items()}
    sat = [r for r in rs if (r["lps"][0] or 0) > 0.999]
    out["p_lp_gt_0999_share"] = len(sat) / len(rs)
    out["p_lp_gt_0999_err"] = (sum(not ok(r) for r in sat) / len(sat)) if sat else None
    return out


########## E: dataset B gold and the left-out-worker comparison ##########

def ratings(task, split):
    """(call_id, i) -> list of the three worker ratings (None for a missing rating)."""
    out = {}
    for u in gold_units(task, split):
        for c in render.calls(task, u):
            for i, d in enumerate(c.schema):
                out[(c.call_id, i)] = u["labels"][f"{c.key}_{d}"]["ratings"]
    return out


def majority_else_median(rs):
    """User rule (12-01). Only for monotonic scales."""
    r = [x for x in rs if x is not None]
    if not r:
        return None
    (v, n), = Counter(r).most_common(1)
    if n * 2 > len(r):
        return v
    s = sorted(r)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def rating_gold(task, split, rs):
    rt = ratings(task, split)
    n_items, n_nomaj, mismatch, n_missing = 0, 0, 0, 0
    lo = {"human": [0, 0], "ai": [0, 0], "ai_pm1": [0, 0], "human_pm1": [0, 0]}
    by = {r["uid"]: r for r in rs}
    for uid, rr in rt.items():
        if uid not in by:
            continue
        n_items += 1
        vals = [x for x in rr if x is not None]
        n_missing += len(vals) < 3
        if max(Counter(vals).values()) * 2 <= len(vals):
            n_nomaj += 1
        g = majority_else_median(rr)
        mismatch += (g is not None and round(g) != by[uid]["gold"])
        # left-out comparison: only where the other two workers agree, so the reference is a clean majority
        for j in range(len(rr)):
            rest = [x for k, x in enumerate(rr) if k != j and x is not None]
            if rr[j] is None or len(rest) != 2 or rest[0] != rest[1]:
                continue
            ref, ai = rest[0], by[uid]["preds"][0]
            lo["human"][0] += rr[j] == ref; lo["human"][1] += 1
            lo["human_pm1"][0] += abs(rr[j] - ref) <= 1; lo["human_pm1"][1] += 1
            lo["ai"][0] += ai == ref; lo["ai"][1] += 1
            lo["ai_pm1"][0] += ai is not None and abs(ai - ref) <= 1; lo["ai_pm1"][1] += 1
    return {"items": n_items, "no_majority": n_nomaj, "missing_rating": n_missing,
            "stored_gold_mismatch": mismatch,
            "left_out": {k: (a / b if b else None) for k, (a, b) in lo.items()}, "left_out_pairs": lo["human"][1]}


########## run ##########

def summary():
    data = {s: {t: rows(t, s) for t in TASKS} for s in ("train", "test")}
    res = {"target": TARGET, "cert_n": CERT_N, "per_task": {}, "rules": {}}
    for s, d in data.items():
        for t, rs in d.items():
            p = res["per_task"].setdefault(t, {})
            p[s] = {"n": len(rs), "acc": sum(map(ok, rs)) / len(rs),
                    "by_label_all9": by_label(rs, lambda r: _min(r["g10"]) is not None and _min(r["g10"]) >= 9),
                    "by_label_p5": by_label(rs, lambda r: r["g5"] == 5),
                    "cofail": cofail(rs), "signals": signals(rs)}
            if t in RATING_TASKS:
                p[s]["gold"] = rating_gold(t, s, rs)
    for name, (grid, keep) in RULES.items():
        tables = {s: {t: {tau: cells(rs, lambda r, tau=tau: keep(r, tau)) for tau in grid} for t, rs in d.items()}
                  for s, d in data.items()}
        tau_all = choose_tau(tables["train"], grid)
        tau_q = choose_tau({t: tables["train"][t] for t in GROUND_TASKS}, grid)
        res["rules"][name] = {"grid": list(grid), "tau_all_tasks": tau_all, "tau_a_only": tau_q,
                              "train": tables["train"], "test": tables["test"]}
    res["class_gate"] = class_gate(data)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "e1.json").write_text(json.dumps(res, indent=1, ensure_ascii=False, default=str))
    _print(res)
    return res


def _fmt(c, n):
    lk = leak(c)
    return f"leak {'-' if lk is None else f'{lk*100:5.1f}%'} send {(c['ts']+c['fs'])/n*100:5.1f}% kept {kept(c):5}"


def _print(res):
    for name, r in res["rules"].items():
        print(f"== {name}: tau(all 7)={r['tau_all_tasks']}  tau(dataset A)={r['tau_a_only']}")
        for tau in {r["tau_all_tasks"], r["tau_a_only"]} - {None}:
            for s in ("train", "test"):
                for t in TASKS:
                    n = res["per_task"][t][s]["n"]
                    print(f"   tau={tau:2} {s:5} {t:22} {_fmt(r[s][t][tau], n)}")
    g = res["class_gate"]
    print(f"== class gate on {g['base']}: tau={g['tau']} open={g['open']}")
    for s in ("train", "test"):
        for t in TASKS:
            print(f"   {s:5} {t:22} {_fmt(g[s][t], res['per_task'][t][s]['n'])}")
    print("== co-failure (test)")
    for t in TASKS:
        cf = res["per_task"][t]["test"]["cofail"]
        print(f"   {t:22} beta={cf['beta_same_wrong']*100:5.1f}%  beta@all10={cf['beta_same_wrong_all10']*100:5.1f}%"
              f"  leak(unanimous)={cf['leak_unanimous_only'] or 0:.3f}  leak(unan&all10)={cf['leak_unanimous_all10'] or 0:.3f}")


if __name__ == "__main__":
    summary()
