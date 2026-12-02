"""E2: a small local grounding checker (the checkpoint in models.local.json) as a second opinion on dataset A (no API calls).

  1. export   (main venv)  -> runs/e2/pairs_<task>_<split>.jsonl   one (doc, claim) pair per scoring unit
  2. score    (.venv-e2)   -> runs/e2/scores_<task>_<split>.jsonl  P(supported), sb/e2_score.py
  3. analyze  (main venv)  -> runs/e2/e2.json

Pairs: a2 doc = chunk, claim = atomic fact (the checker's own setting).
a3 doc = chunk, claim = subquery; a1 doc = the pre-selected facts, claim = subquery.
The last two give the checker a question, not a claim, so they are exploratory.
Rules are chosen on train (one checker threshold for every task) and test is scored once.

  PYTHONPATH=. .venv/bin/python -m sb.e2 export
  .venv-e2/bin/python sb/e2_score.py runs/e2
  PYTHONPATH=. .venv/bin/python -m sb.e2 analyze
"""
import json
import sys

from . import e1, render
from .common import GROUND_TASKS, LIST_TASKS, read_jsonl, RUNS, T, units, write_jsonl

OUT = RUNS / "e2"
TARGET = e1.TARGET
CUTS = [0.5, 0.7, 0.8, 0.9, 0.95, 0.98, 0.99]


def pairs(task, split):
    out = []
    for u in units(task, split):
        inp = u["inputs"]
        for c in render.calls(task, u):
            if task == T["a2"]:
                out += [{"uid": [c.call_id, i], "doc": inp["chunks"][c.key], "claim": inp["atomic_facts"][n]}
                        for i, n in enumerate(inp["atomic_facts"])]
            elif task == T["a3"]:
                out += [{"uid": [c.call_id, i], "doc": inp["chunks"][c.key], "claim": inp["subqueries"][n]}
                        for i, n in enumerate(inp["subqueries"])]
            else:
                facts = inp["query_fact_relevance_preselected"].get(c.key) or []
                doc = "\n".join(inp["atomic_facts"][f] for f in facts if f in inp["atomic_facts"])
                out.append({"uid": [c.call_id, 0], "doc": doc, "claim": inp["subqueries"][c.key]})
    return out


def export():
    for t in GROUND_TASKS:
        for s in ("train", "test"):
            p = pairs(t, s)
            write_jsonl(OUT / f"pairs_{t}_{s}.jsonl", p)
            print(t, s, len(p))


def load(task, split):
    """e1 rows with the checker's P(supported) as 'mc' (None when not scored)."""
    sc = {tuple(r["uid"]): r["p"] for r in read_jsonl(OUT / f"scores_{task}_{split}.jsonl")}
    rows = e1.rows(task, split)
    for r in rows:
        r["mc"] = sc.get(tuple(r["uid"]))
    return rows


def mc_label(r, cut):
    return None if r["mc"] is None else r["mc"] >= cut


def mc_agree(r):
    """The checker's probability for the AI's own label (P(supported) for a positive label, else 1 - it)."""
    if r["mc"] is None:
        return None
    return r["mc"] if r["preds"][0] is True else 1 - r["mc"]


def analyze():
    tasks = [t for t in GROUND_TASKS if all((OUT / f"scores_{t}_{s}.jsonl").exists() for s in ("train", "test"))]
    data = {s: {t: load(t, s) for t in tasks} for s in ("train", "test")}
    res = {"target": TARGET, "per_task": {}, "rules": {}}
    for s, d in data.items():
        for t, rs in d.items():
            wrong = [r for r in rs if not e1.ok(r)]
            # high-grade errors: all three models >= 9 (1-10) and wrong
            hi = [r for r in wrong if e1._min(r["g10"]) is not None and e1._min(r["g10"]) >= 9]
            mc_acc = {str(c): sum(mc_label(r, c) == r["gold"] for r in rs) / len(rs) for c in CUTS}
            res["per_task"].setdefault(t, {})[s] = {
                "n": len(rs), "scored": sum(r["mc"] is not None for r in rs),
                "p_acc": sum(map(e1.ok, rs)) / len(rs), "mc_acc": mc_acc,
                "mc_auroc_gold": e1.auroc([(r["gold"] is True, r["mc"]) for r in rs]),
                # does the checker side with the humans on the AI's confident mistakes?
                "hi_err": len(hi),
                "hi_err_by_ai_label": {str(k): sum(r["preds"][0] is k for r in hi) for k in (True, False)},
                "hi_err_mc_sides_with_gold": {str(c): (sum(mc_label(r, c) == r["gold"] for r in hi) / len(hi))
                                              if hi else None for c in CUTS},
                "hi_err_mc_sides_by_ai_label": {str(k): sum(mc_label(r, 0.5) == r["gold"] for r in hi if r["preds"][0] is k)
                                                for k in (True, False)},
                # AUROC for 'the primary label is correct'; mc_agree = checker's probability for the AI's label
                "agree_auroc": {"mc_agree": e1.auroc([(e1.ok(r), mc_agree(r)) for r in rs]),
                                "sum_g10": e1.auroc([(e1.ok(r), e1._sum(r["g10"])) for r in rs]),
                                "sum_g10_plus_mc": e1.auroc([(e1.ok(r), (e1._sum(r["g10"]) or 0) / 30 + (mc_agree(r) or 0))
                                                             for r in rs]),
                                "agree_then_sum_g10": e1.auroc([(e1.ok(r), e1.SIGNALS["agree_then_sum_g10"](r)) for r in rs]),
                                "agree_then_sum_g10_plus_mc": e1.auroc([(e1.ok(r), e1.SIGNALS["agree_then_sum_g10"](r)
                                                                         + 10 * (mc_agree(r) or 0)) for r in rs])}}
    # rules: the e1 best rule (unanimous + sum of 1-10 grades >= tau) plus 'the checker agrees with the AI label'
    for cut in CUTS:
        def keep(r, tau, cut=cut):
            return e1.unanimous(r) and (e1._sum(r["g10"]) or 0) >= tau and mc_label(r, cut) == r["preds"][0]
        grid = list(range(3, 31))
        tables = {s: {t: {tau: e1.cells(rs, lambda r, tau=tau: keep(r, tau)) for tau in grid} for t, rs in d.items()}
                  for s, d in data.items()}
        res["rules"][f"unan_sum_ge+mc{cut}"] = {
            "tau_a": e1.choose_tau(tables["train"], grid),
            "tau_a2_a3": e1.choose_tau({t: tables["train"][t] for t in LIST_TASKS
                                          if t in tables["train"]}, grid),
            "train": tables["train"], "test": tables["test"]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "e2.json").write_text(json.dumps(res, indent=1, default=str))
    _print(res)
    return res


def _print(res):
    for t, d in res["per_task"].items():
        for s, p in d.items():
            print(f"{s:5} {t:22} n={p['n']} scored={p['scored']} p_acc={p['p_acc']:.3f} "
                  f"mc_acc@.5={p['mc_acc']['0.5']:.3f} mc_auroc={p['mc_auroc_gold'] or 0:.3f} "
                  f"hi_err={p['hi_err']} {p['hi_err_by_ai_label']} mc_sides@.5={p['hi_err_mc_sides_with_gold']['0.5']}")
    for name, r in res["rules"].items():
        print(f"== {name}: tau(dataset A)={r['tau_a']} tau(a2+a3)={r['tau_a2_a3']}")


if __name__ == "__main__":
    {"export": export, "analyze": analyze}[sys.argv[1]]()
