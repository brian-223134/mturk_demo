"""Analysis for the confidence study (CONF_DEFS.md 5): separation, monotonicity, tau, worker agreement, files.

All routing numbers follow the reference score_routing.py definitions (route / best_tau copied in spirit):
  keep = conf >= tau; routing_acc = share of units where keep == (AI label correct)
  best tau = max routing_acc, ties -> lower request rate.
"""
import json
import math
import random
import subprocess
import sys
from collections import Counter, defaultdict

from . import confx, render
from .common import (DATA, data_file, dataset_of, DS_A, GROUND_TASKS, LIST_TASKS, read_jsonl, RUNS, T, TASKS, units,
    write_jsonl)
from . import labels as L

TEST_DATA = RUNS.parent / "handoff_v2_with_test" / "handoff_v2" / "data"
SUBMIT = confx.OUT / "submit"
GRADE_TAUS = [0.0, 0.25, 0.5, 0.75, 1.0, math.inf]          # keep all, >=2, >=3, >=4, >=5, send all
GRADE_NAME = {0.0: "1", 0.25: "2", 0.5: "3", 0.75: "4", 1.0: "5", math.inf: "all"}


def gold_units(task, split):
    if split == "train":
        return units(task, "train")
    return read_jsonl(TEST_DATA / dataset_of(task) / f"{task}_test.jsonl")


def run_name(cond):
    return "noskill" if cond == "A" else f"X_{cond}"


TWO_TURN = True          # adopted after the pilot (CONF_DEFS.md change log)


def tab(task, split, cond):
    if TWO_TURN and confx.CONDS[cond][1]:
        t = confx.table2(task, split, cond, gold_units(task, split))
    else:
        t = confx.table(task, split, run_name(cond), cond, gold_units(task, split))
    return [x for x in t if x["gold"] is not None]


def worker_spread(task, split):
    """Dataset B: (call_id, i) -> max - min of the three worker ratings."""
    out = {}
    for u in gold_units(task, split):
        for c in render.calls(task, u):
            for i, d in enumerate(c.schema):
                lab = u["labels"][f"{c.key}_{d}"]
                if lab["mean"] is not None:
                    r = [x for x in lab["ratings"] if x is not None]
                    out[(c.call_id, i)] = max(r) - min(r)
    return out


########## measures ##########

def auroc(units_):
    pos = [c for ok, c in units_ if ok]
    neg = [c for ok, c in units_ if not ok]
    if not pos or not neg:
        return float("nan")
    allc = sorted([(c, 1) for c in pos] + [(c, 0) for c in neg])
    rsum, i = 0.0, 0
    while i < len(allc):
        j = i
        while j + 1 < len(allc) and allc[j + 1][0] == allc[i][0]:
            j += 1
        r = (i + j) / 2 + 1
        rsum += r * sum(allc[k][1] for k in range(i, j + 1))
        i = j + 1
    return (rsum - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def spearman(xs, ys):
    def ranks(v):
        order = sorted(range(len(v)), key=lambda k: v[k])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx)); sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return sxy / (sx * sy) if sx and sy else float("nan")


def route(task, rows, conf_key, tau):
    n = len(rows)
    keep = [(x[conf_key] or 0.0) >= tau for x in rows]
    ok = [x["pred"] == x["gold"] for x in rows]
    pairs = [(x["gold"], x["pred"] if k else x["gold"]) for x, k in zip(rows, keep)]
    return {"tau": tau, "routing_acc": sum(k == o for k, o in zip(keep, ok)) / n,
            "request_rate": 1 - sum(keep) / n, "metric_after": L.metric(task, pairs),
            "kept_acc": (sum(o for k, o in zip(keep, ok) if k) / sum(keep)) if any(keep) else float("nan")}


def best_tau(task, rows, conf_key, cands=None):
    if cands is None:
        cands = sorted({(x[conf_key] or 0.0) for x in rows}) + [math.inf]
    return max((route(task, rows, conf_key, t) for t in cands), key=lambda r: (r["routing_acc"], -r["request_rate"]))


def by_grade(rows, conf_key="vb"):
    g = defaultdict(lambda: [0, 0])
    for x in rows:
        v = x[conf_key]
        k = "missing" if v is None else GRADE_NAME.get(v, f"{v:.2f}")
        g[k][0] += 1
        g[k][1] += x["pred"] == x["gold"]
    return {k: {"n": n, "acc": c / n} for k, (n, c) in sorted(g.items())}


def bootstrap_tau(task, rows, conf_key, cands, n=1000, seed=0):
    rng = random.Random(seed)
    c = Counter()
    for _ in range(n):
        s = [rows[rng.randrange(len(rows))] for _ in rows]
        c[best_tau(task, s, conf_key, cands)["tau"]] += 1
    return {GRADE_NAME.get(t, t): k / n for t, k in sorted(c.items())}


def summarize(task, split, cond, boot=False):
    rows = tab(task, split, cond)
    ok = [x["pred"] == x["gold"] for x in rows]
    out = {"task": task, "split": split, "cond": cond, "n": len(rows), "acc": sum(ok) / len(rows),
           "metric": L.metric(task, [(x["gold"], x["pred"]) for x in rows]),
           "auroc_lp": auroc([(o, x["lp"]) for o, x in zip(ok, rows)])}
    if confx.CONDS[cond][1]:
        vb = [x["vb"] if x["vb"] is not None else 0.0 for x in rows]
        out.update({"missing_vb": sum(x["vb"] is None for x in rows) / len(rows),
                    "auroc_vb": auroc(list(zip(ok, vb))),
                    "spearman_vb": spearman(vb, [int(o) for o in ok]),
                    "grades": by_grade(rows),
                    "best_vb": best_tau(task, rows, "vb", GRADE_TAUS),
                    "at4": route(task, rows, "vb", 0.75), "at3": route(task, rows, "vb", 0.5),
                    "at5": route(task, rows, "vb", 1.0)})
        if boot:
            out["boot_tau"] = bootstrap_tau(task, rows, "vb", GRADE_TAUS)
    out["best_lp"] = best_tau(task, rows, "lp")
    if task not in GROUND_TASKS:
        sp = worker_spread(task, split)
        by = defaultdict(list)
        for x in rows:
            by[min(sp.get((x["call_id"], x["i"]), 0), 2)].append(x)
        out["by_spread"] = {str(s): {"n": len(v), "acc": sum(x["pred"] == x["gold"] for x in v) / len(v),
                                     "mean_vb": (sum((x["vb"] or 0) for x in v) / len(v)) if confx.CONDS[cond][1] else None,
                                     "mean_lp": sum(x["lp"] for x in v) / len(v)}
                            for s, v in sorted(by.items())}
    return out


########## files in the reference format and score_routing.py ##########

def write_submit(task, split, cond, conf_key, tag):
    """runs/confx/submit/<tag>/<ds>_<task>_<noskill|skill>_<split>.jsonl with labels and confidence."""
    ds = dataset_of(task)
    rows_by_call = {r["call_id"]: r for r in read_jsonl(RUNS / "labels" / run_name(cond) / f"{task}_{split}.jsonl")}
    t = confx.table(task, split, run_name(cond), cond)
    conf = defaultdict(dict)
    for x in t:
        v = x[conf_key] if x[conf_key] is not None else 0.0
        c = conf[x["uid"]]
        if task in LIST_TASKS:
            c.setdefault(task, {}).setdefault(x["key"][0], {})[x["key"][1]] = round(v, 6)
        elif task == T["a1"]:
            c.setdefault(task, {})[x["key"][0]] = round(v, 6)
        else:
            c[x["key"][0]] = round(v, 6)
    out = []
    for u in units(task, split):
        labels = {}
        for c in render.calls(task, u):
            pred = rows_by_call[c.call_id]["pred"]
            if task in LIST_TASKS:
                labels.setdefault(task, {})[c.key] = pred or []
            elif task == T["a1"]:
                labels.setdefault(task, {})[c.key] = pred or "Not covered"
            else:
                for d in c.schema:
                    if pred and d in pred:
                        labels[f"{c.key}_{d}"] = pred[d]
        out.append({"id": u["id"], "labels": labels, "confidence": conf.get(u["id"], {})})
    side = "noskill" if not confx.CONDS[cond][0] else "skill"
    path = SUBMIT / tag / f"{ds}_{task}_{side}_{split}.jsonl"
    write_jsonl(path, out)
    return path


def score_routing(task, split, path, threshold=None):
    ds = dataset_of(task)
    gold = (data_file(task, "train") if split == "train" else TEST_DATA / ds / f"{task}_test.jsonl")
    out = path.with_suffix(f".score{'' if threshold is None else '_tau'}.json")
    cmd = [sys.executable, "-I", str(DATA.parent / "handoff_v2_with_test" / "handoff_v2" / "scripts" / "score_routing.py"),
           ds, task, str(path), "--gold", str(gold), "--json", str(out)]
    if ds == DS_A["dir"]:
        cmd += ["--universe", str(gold)]
    if threshold is not None:
        cmd += ["--threshold", str(threshold)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0 or "WARNING" in p.stdout + p.stderr:
        print(p.stdout, p.stderr)
    return json.loads(out.read_text())


def pilot(conds=("A", "C", "B5", "Bbin", "D5", "Dbin", "R5", "E5", "Ebin"), tasks=TASKS, split="train", boot=True,
          out="pilot2"):
    res = {}
    for t in tasks:
        for c in conds:
            try:
                res[f"{t}/{c}"] = summarize(t, split, c, boot=boot and confx.CONDS[c][1] is not None)
            except FileNotFoundError:
                pass
    (confx.OUT / f"{out}_{split}.json").write_text(json.dumps(res, indent=1, default=str))
    return res


########## frozen before test ##########

TEST_CONDS = ["E5", "D5", "Ebin", "R5", "B5"]        # in run order; B5 is dropped if the budget runs short
METHODS = ("lp", "vb", "vblp")                          # vblp = grade + 0.2 * logprob (ties inside a grade)


def with_methods(rows):
    for x in rows:
        x["vblp"] = (x["vb"] or 0.0) + 0.2 * x["lp"] if "vb" in x else None
    return rows


def freeze_tau(tasks=TASKS):
    """Train tau per task / condition / method by the reference rule (max routing accuracy). -> tau_train.json"""
    out = {}
    for t in tasks:
        for c in ["A", "C"] + TEST_CONDS:
            rows = with_methods(tab(t, "train", c))
            for m in METHODS:
                if m != "lp" and not confx.CONDS[c][1]:
                    continue
                if m == "vb" and c.endswith("bin"):
                    cands = [0.0, 1.0, math.inf]
                elif m == "vb":
                    cands = GRADE_TAUS
                else:
                    cands = None
                b = best_tau(t, rows, m, cands)
                out[f"{t}/{c}/{m}"] = {"tau": b["tau"], "train": b}
    (confx.OUT / "tau_train.json").write_text(json.dumps(out, indent=1, default=str))
    return out


########## test scoring ##########

def submit_rows(task, split, cond, rows, method, tag):
    """Reference-format file from scored rows (labels from the label source run, confidence = rows[method])."""
    ds = dataset_of(task)
    src = run_name(cond) if not confx.CONDS[cond][1] else confx.label_source(cond)
    preds = {r["call_id"]: r["pred"] for r in read_jsonl(RUNS / "labels" / src / f"{task}_{split}.jsonl")}
    allrows = confx.table(task, split, src, "C")             # every scoring unit, gold or not
    val = {(x["call_id"], x["i"]): x.get(method) for x in rows}
    conf = defaultdict(dict)
    for x in allrows:
        v = val.get((x["call_id"], x["i"]))
        v = 0.0 if v is None else v
        c = conf[x["uid"]]
        if task in LIST_TASKS:
            c.setdefault(task, {}).setdefault(x["key"][0], {})[x["key"][1]] = round(v, 6)
        elif task == T["a1"]:
            c.setdefault(task, {})[x["key"][0]] = round(v, 6)
        else:
            c[x["key"][0]] = round(v, 6)
    out = []
    for u in units(task, split):
        labels = {}
        for c in render.calls(task, u):
            pred = preds.get(c.call_id)
            if task in LIST_TASKS:
                labels.setdefault(task, {})[c.key] = pred or []
            elif task == T["a1"]:
                labels.setdefault(task, {})[c.key] = pred or "Not covered"
            else:
                for d in c.schema:
                    if pred and d in pred:
                        labels[f"{c.key}_{d}"] = pred[d]
        out.append({"id": u["id"], "labels": labels, "confidence": conf.get(u["id"], {})})
    side = "skill" if confx.CONDS[cond][0] else "noskill"
    path = SUBMIT / tag / f"{ds}_{task}_{side}_{split}.jsonl"
    write_jsonl(path, out)
    return path


def score_test(tasks=TASKS, conds=None):
    taus = json.loads((confx.OUT / "tau_train.json").read_text())
    conds = conds or ["A", "C"] + TEST_CONDS
    res = {}
    for t in tasks:
        sp = worker_spread(t, "test") if t not in GROUND_TASKS else {}
        for c in conds:
            try:
                rows = with_methods(tab(t, "test", c))
            except FileNotFoundError:
                continue
            ok = [x["pred"] == x["gold"] for x in rows]
            for m in METHODS:
                if m != "lp" and not confx.CONDS[c][1]:
                    continue
                key = f"{t}/{c}/{m}"
                tau = float(taus[key]["tau"])
                path = submit_rows(t, "test", c, rows, m, f"{c}_{m}")
                off = score_routing(t, "test", path, threshold=tau)
                r = {"n": len(rows), "acc": sum(ok) / len(rows),
                     "metric": L.metric(t, [(x["gold"], x["pred"]) for x in rows]),
                     "auroc": auroc([(o, x[m] if x[m] is not None else 0.0) for o, x in zip(ok, rows)]),
                     "tau_train": tau, "official": off}
                if m == "vb":
                    r["grades"] = by_grade(rows)
                    r["spearman"] = spearman([x["vb"] or 0.0 for x in rows], [int(o) for o in ok])
                    r["at"] = {g: route(t, rows, "vb", v) for g, v in (("3", .5), ("4", .75), ("5", 1.0))}
                    r["missing"] = sum(x["vb"] is None for x in rows) / len(rows)
                if sp:
                    by = defaultdict(list)
                    for x in rows:
                        by[min(sp.get((x["call_id"], x["i"]), 0), 2)].append(x)
                    r["by_spread"] = {str(s): {"n": len(v), "acc": sum(x["pred"] == x["gold"] for x in v) / len(v),
                                               "mean_conf": sum((x[m] or 0.0) for x in v) / len(v)}
                                      for s, v in sorted(by.items())}
                res[key] = r
    (confx.OUT / "test_scores.json").write_text(json.dumps(res, indent=1, default=str))
    return res
