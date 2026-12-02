"""Confidence for routing, from the token logprobs saved with every labeling call (no new calls).

One labeling call answers several scoring units at once (a chunk's facts, a review's four dimensions). For each
scoring unit we read the model's distribution over the possible answers at the token that decides it:

  B (1-5 ratings)   the digit token after "<dim>": ; top-5 digits renormalized over 1..5
  a1 (one label)    the first token of the value ("Cover" | "Not"); renormalized over the two
  list tasks        the model writes ["Atomic fact1", "Atomic fact3"] in order. Decision points:
                      open   ' ["' (non-empty) vs ' []'                      -> P(reach step 0)
                      item k the number token after "Atomic fact"/"Core subquery" -> P(name | step k)
                      sep k  '",' (continue) vs '"]' (stop)                  -> P(reach step k+1)
                    P(name included) = max over steps k of P(reach k) * P(name | step k). After the last item (or
                    for an empty list) the model could have gone on with an unknown name: every unselected name
                    after the last selected one gets at least P(continue there).  This is a local approximation
                    (it does not multiply the whole path), chosen so that an unsure stop lowers the confidence of
                    the names it would have reached.
  confidence = probability of the label the model actually gave. A call that failed, did not parse, or has no
  logprobs gives confidence 0 for its units (the scorer then always sends them to a person).
"""
import re

from . import labels as L
from . import render
from .common import dataset_of, DS_A, GROUND_TASKS, LIST_TASKS, read_jsonl, RUNS, T, units, write_jsonl

LIST_KEY = {T["a2"]: "grounded", T["a3"]: "covered"}
NAME_RE = {T["a2"]: re.compile(r"Atomic fact\s*(\d+)"),
           T["a3"]: re.compile(r"Core subquery\s*(\d+)")}
OUT = RUNS / "routing"


def _p(lp):
    import math
    return math.exp(lp) if lp > -50 else 0.0


class Tokens:
    def __init__(self, logprobs):
        self.toks = logprobs or []
        self.start, pos = [], 0
        for t in self.toks:
            self.start.append(pos)
            pos += len(t["token"])
        self.text = "".join(t["token"] for t in self.toks)

    def at(self, offset):
        """Index of the token that contains character `offset`."""
        lo, hi = 0, len(self.start) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.start[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def alts(self, i):
        """[(token, prob)] at position i, the chosen token included even when it is not in the top 5."""
        t = self.toks[i]
        out = [(a["token"], _p(a["logprob"])) for a in t.get("top_logprobs") or []]
        if t["token"] not in [a for a, _ in out]:
            out.append((t["token"], _p(t["logprob"])))
        return out


def _norm(d):
    s = sum(d.values())
    return {k: v / s for k, v in d.items()} if s > 0 else None


def _likert(tk, dim):
    m = re.search(r'"' + re.escape(dim) + r'"\s*:\s*"?(\d)', tk.text)
    if not m:
        return None
    d = {}
    for tok, p in tk.alts(tk.at(m.start(1))):
        s = tok.strip().strip('"')
        if s in ("1", "2", "3", "4", "5"):
            d[int(s)] = d.get(int(s), 0) + p
    return _norm(d)


def _coverage(tk):
    m = re.search(r'"coverage"\s*:\s*"\s*(\S)', tk.text)
    if not m:
        return None
    d = {}
    for tok, p in tk.alts(tk.at(m.start(1))):
        s = tok.strip().strip('"').lower()
        if s.startswith("not"):
            d["Not covered"] = d.get("Not covered", 0) + p
        elif s.startswith("c"):
            d["Covered"] = d.get("Covered", 0) + p
    return _norm(d)


def _list(task, tk, names):
    """-> {name: P(included)} or None."""
    m = re.search(r'"' + LIST_KEY[task] + r'"\s*:\s*(\[)', tk.text)
    if not m:
        return None
    num = {int(re.search(r"(\d+)$", n).group(1)): n for n in names}
    # open: non-empty vs empty
    d = {"go": 0.0, "stop": 0.0}
    for tok, p in tk.alts(tk.at(m.start(1))):
        if "[]" in tok:
            d["stop"] += p
        elif "[" in tok:
            d["go"] += p
    reach = (_norm(d) or {"go": 1.0})["go"]
    incl = {n: 0.0 for n in names}
    last = None
    close = tk.text.find("]", m.end(1))
    for it in NAME_RE[task].finditer(tk.text, m.end(1), close if close > 0 else len(tk.text)):
        dist = {}
        for tok, p in tk.alts(tk.at(it.start(1))):
            s = tok.strip()
            if s.isdigit() and int(s) in num:
                dist[num[int(s)]] = dist.get(num[int(s)], 0) + p
        dist = _norm(dist) or {}
        for n, p in dist.items():
            incl[n] = max(incl[n], reach * p)
        last = int(it.group(1))
        # separator: continue vs stop
        d = {"go": 0.0, "stop": 0.0}
        for tok, p in tk.alts(tk.at(it.end(1))):
            if "]" in tok:
                d["stop"] += p
            elif "," in tok:
                d["go"] += p
        reach = (_norm(d) or {"go": 0.0})["go"]
    for k, n in num.items():                   # an unknown next name after the stop
        if last is None or k > last:
            incl[n] = max(incl[n], reach)
    return incl


def dists(call, unit, row, lp):
    """-> list aligned with labels.decisions(call, unit, ...): {value: prob} or None per scoring unit.
    Values use the scorer's terms: bool for dataset A, int 1-5 for dataset B."""
    tk = Tokens(lp)
    ok = row and row.get("pred") is not None and lp and tk.text.strip() == (row.get("raw") or "").strip()
    if call.task in LIST_TASKS:
        names = L._names(call, unit)
        inc = _list(call.task, tk, names) if ok else None
        return [({True: inc[n], False: 1 - inc[n]} if inc else None) for n in names]
    if call.task == T["a1"]:
        d = _coverage(tk) if ok else None
        return [({True: d.get("Covered", 0), False: d.get("Not covered", 0)} if d else None)]
    return [(_likert(tk, dim) if ok else None) for dim in call.schema]


def pred_values(call, unit, pred):
    """The scorer's view of the model's label per scoring unit (same order as dists)."""
    if call.task in LIST_TASKS:
        ps = set(pred or [])
        return [n in ps for n in L._names(call, unit)]
    if call.task == T["a1"]:
        return [str(pred or "Not covered").strip().lower() == "covered"]
    return [round(float((pred or {}).get(d, 3))) for d in call.schema]


def unit_keys(call, unit):
    """Confidence keys per scoring unit, for the submission file."""
    if call.task in LIST_TASKS:
        return [(call.key, n) for n in L._names(call, unit)]
    if call.task == T["a1"]:
        return [(call.key,)]
    return [(f"{call.key}_{d}",) for d in call.schema]


def golds(call, unit):
    """Human label per scoring unit in the scorer's terms; None where the scorer skips the unit (no rating)."""
    g = L.gold(call, unit)
    if call.task in LIST_TASKS:
        return [n in set(g) for n in L._names(call, unit)]
    if call.task == T["a1"]:
        return [g == "Covered"]
    return [(round(g[d]["median"]) if g[d]["mean"] is not None else None) for d in call.schema]


def _load(run, task, split):
    base = RUNS / "labels" / run / f"{task}_{split}"
    rows = {r["call_id"]: r for r in read_jsonl(f"{base}.jsonl")}
    lps = {r["call_id"]: r["logprobs"] for r in read_jsonl(f"{base}.logprobs.jsonl")}
    return rows, lps


def per_unit(task, split, run):
    """-> [{call_id, unit_id, i, key, pred, conf, dist, gold?}] for every scoring unit."""
    rows, lps = _load(run, task, split)
    out = []
    for u in units(task, split):
        for c in render.calls(task, u):
            r, lp = rows.get(c.call_id), lps.get(c.call_id)
            ds = dists(c, u, r, lp)
            pv = pred_values(c, u, r["pred"] if r else None)
            keys = unit_keys(c, u)
            gold = golds(c, u) if "labels" in u else [None] * len(pv)
            for i, (d, p, k, g) in enumerate(zip(ds, pv, keys, gold)):
                out.append({"call_id": c.call_id, "unit_id": u["id"], "i": i, "key": k, "pred": p,
                            "conf": (d or {}).get(p, 0.0) if d else 0.0, "dist": d, "gold": g})
    return out


def write_pred(task, split, run, cond):
    """Labels (copied from the existing submission file) + confidence, in the reference routing format."""
    ds = dataset_of(task)
    labels = {r["id"]: r["labels"] for r in read_jsonl(RUNS / "submit" / f"{ds}_{task}_{cond}_{split}.jsonl")}
    conf = {}
    for x in per_unit(task, split, run):
        c = conf.setdefault(x["unit_id"], {})
        if task in LIST_TASKS:
            c.setdefault(task, {}).setdefault(x["key"][0], {})[x["key"][1]] = round(x["conf"], 6)
        elif task == T["a1"]:
            c.setdefault(task, {})[x["key"][0]] = round(x["conf"], 6)
        else:
            c[x["key"][0]] = round(x["conf"], 6)
    path = OUT / f"{ds}_{task}_{cond}_{split}.jsonl"
    write_jsonl(path, [{"id": uid, "labels": lab, "confidence": conf.get(uid, {})} for uid, lab in labels.items()])
    return path


########## files and train scoring ##########

RUNS_OF = {("noskill", "train"): lambda t: "noskill", ("noskill", "test"): lambda t: "noskill",
           ("skill", "test"): lambda t: "G_graph", ("skillflat", "test"): lambda t: "G_flat"}


def final_train_run(task):
    import json
    b = json.loads((RUNS / "builds" / f"G_{task}.jsonl").read_text().splitlines()[0])
    return f"G_{task}_{b['final_round']}"


def write_all(tasks):
    paths = {}
    for t in tasks:
        for (cond, split), f in {**RUNS_OF, ("skill", "train"): final_train_run}.items():
            paths[(t, cond, split)] = write_pred(t, split, f(t), cond)
    return paths


def score_train(tasks):
    """The reference score_routing.py on train for w/o. and w. graph -> {(task, cond): result json}."""
    import json, subprocess, sys
    from .common import DATA, data_file
    res = {}
    for t in tasks:
        ds = dataset_of(t)
        for cond in ("noskill", "skill"):
            out = OUT / f"{ds}_{t}_{cond}_train.score.json"
            cmd = [sys.executable, "-I", str(DATA / "scripts" / "score_routing.py"), ds, t,
                   str(OUT / f"{ds}_{t}_{cond}_train.jsonl"), "--gold", str(data_file(t, "train")), "--json", str(out)]
            if ds == DS_A["dir"]:
                cmd += ["--universe", str(data_file(t, "train"))]
            p = subprocess.run(cmd, capture_output=True, text=True)
            print(f"== {t} {cond}\n{p.stdout}{p.stderr}", end="")
            res[(t, cond)] = json.loads(out.read_text())
    return res
