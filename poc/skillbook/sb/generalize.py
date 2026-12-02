"""Does a confidence routing rule carry over to a dataset it was not chosen on? (no API calls)

Concern (12-02 review): a confidence method or cut fitted to one dataset may not hold on another. Every dataset here
is labeled with its Skillbook (datasets A, B: condition C; the public datasets: condition S), and only methods with
the same definition everywhere are compared (no per-dataset gate, no checker, which exists for grounding data only).

  in-dataset  method and tau chosen on the dataset's own train (the current procedure), test scored once
  global      one method and tau for all datasets: train miss < 1% in every dataset, scored on each test
  lodo        leave one dataset out: method and tau chosen on the other datasets' train only (miss < 1% in each
              of them), scored on the held-out dataset's test (the closest stand-in for a new dataset with no tuning)
  lodo_pooled the same, but the other datasets' train is pooled into one set (miss < 1% overall)
  transfer    the rule each dataset picks on its own train, applied to every other dataset's test
  fixed       rules set in advance with no tuning at all (e.g. all three labelers at 10), on every test
  calib       error rate by the primary labeler's 1-10 grade per dataset: does a grade mean the same thing?

Miss = wrong labels the AI kept / all labels (< 1%, pooled over a dataset's tasks, decision 7). Among methods meeting
it, the one with the lowest train leak (95% Wilson upper bound, pooled over the datasets used for choosing).

  PYTHONPATH=. .venv/bin/python -m sb.generalize       # -> runs/generalize/generalize.json
"""
import json

from . import e1, select_miss as S
from .common import DS_A, DS_B, RUNS, TASKS

OUT = RUNS / "generalize"
COMMON = ("p_g10_ge", "all_ge", "unan_all_ge", "unan_sum_ge", "unan_all_ge_lp999")
# set in advance, never tuned: (method, tau). unan_all_ge_lp999 at tau 1 = unanimous + primary logprob > 0.999
FIXED = (("p_g10_ge", 10), ("all_ge", 10), ("unan_all_ge", 10), ("unan_all_ge_lp999", 1), ("unan_all_ge_lp999", 10))


def methods():
    return {k: v for k, v in S.methods(False).items() if k in COMMON}


def score(rows, keep, tau):
    c = e1.cells(rows, lambda r: keep(r, tau))
    n = sum(c.values())
    return {**c, "miss": c["fk"] / n if n else None, "leak": e1.leak(c),
            "send": (c["ts"] + c["fs"]) / n if n else None}


def choose(train, ms):
    """train: {dataset: rows}. -> (picked method or None, {method: tau or None}) with miss < 1% in every dataset."""
    res = S.evaluate({"train": train}, ms, "task")
    return S.pick(res), {k: v["tau"] for k, v in res.items()}


def run_scheme(data, ms, choose_on):
    """choose_on(target dataset) -> datasets whose train picks the rule. -> {dataset: {picked, methods: {...}}}."""
    out = {}
    for d in data:
        src = choose_on(d)
        picked, taus = choose({s: data[s]["train"] for s in src}, ms)
        out[d] = {"chosen_on": src, "picked": picked,
                  "methods": {k: {"tau": t, "test": None if t is None else score(data[d]["test"], ms[k][2], t)}
                              for k, t in taus.items()}}
    return out


def transfer(data, ms, own):
    """own: the in-dataset result. -> {source: {rule, target: test score}} for sources that picked a rule."""
    out = {}
    for src, v in own.items():
        if v["picked"] is None:
            continue
        k, t = v["picked"], v["methods"][v["picked"]]["tau"]
        out[src] = {"rule": [k, t], "targets": {d: score(data[d]["test"], ms[k][2], t) for d in data}}
    return out


def fixed(data, ms):
    return {f"{k}@{t}": {d: score(data[d]["test"], ms[k][2], t) for d in data} for k, t in FIXED}


def calib(rows):
    """{grade: {n, err}} for the primary labeler's 1-10 grade, plus the unanimous subset."""
    out = {"primary": {}, "unanimous": {}}
    for r in rows:
        g = r["g10"][0]
        if g is None:
            continue
        for key, use in (("primary", True), ("unanimous", e1.unanimous(r))):
            if use:
                b = out[key].setdefault(g, {"n": 0, "err": 0})
                b["n"] += 1
                b["err"] += not e1.ok(r)
    return out


def load():
    """-> {dataset: {split: rows}}: datasets A and B pooled over their tasks, the public datasets with the
    Skillbook (main gold: first variant, nominal no-majority items strict)."""
    from . import ext
    data = {DS_A["name"]: {}, DS_B["name"]: {}}
    sm, _ = S.load()
    for s in ("train", "test"):
        for name, ts in S.DATASETS.items():
            data[name][s] = [r for t in ts if t in TASKS for r in sm[s][t]]
    ext.COND = "S"
    for ds in ext.DATASETS:
        variant = next(iter(ext.gold_variants(ds)))
        data[ds] = {s: ext.with_gold(ext.rows(ds, s), ds, variant, "strict") for s in ("train", "test")}
    return data


def analyze(data):
    ms = methods()
    names = list(data)
    out = {"target": S.TARGET, "methods": {k: v[0] for k, v in ms.items()},
           "n": {d: {s: len(rs) for s, rs in data[d].items()} for d in names},
           "acc": {d: {s: sum(e1.ok(r) for r in rs) / max(len(rs), 1) for s, rs in data[d].items()} for d in names}}
    out["in_dataset"] = run_scheme(data, ms, lambda d: [d])
    out["global"] = run_scheme(data, ms, lambda d: names)
    out["lodo"] = run_scheme(data, ms, lambda d: [x for x in names if x != d])
    pooled = {d: {"train": [r for x in names if x != d for r in data[x]["train"]], "test": data[d]["test"]}
              for d in names}
    lp = {}
    for d in names:
        picked, taus = choose({"rest": pooled[d]["train"]}, ms)
        lp[d] = {"chosen_on": [x for x in names if x != d], "picked": picked,
                 "methods": {k: {"tau": t, "test": None if t is None else score(data[d]["test"], ms[k][2], t)}
                             for k, t in taus.items()}}
    out["lodo_pooled"] = lp
    out["transfer"] = transfer(data, ms, out["in_dataset"])
    out["fixed"] = fixed(data, ms)
    out["calib"] = {d: {s: calib(rs) for s, rs in data[d].items()} for d in names}
    return out


def _fmt(m):
    if m is None:
        return "τ=None"
    lk = "-" if m["leak"] is None else f"{m['leak'] * 100:.1f}%"
    return f"miss {m['miss'] * 100:.2f}% leak {lk} send {m['send'] * 100:.0f}%"


def _print(out):
    for scheme in ("in_dataset", "global", "lodo", "lodo_pooled"):
        print(f"\n== {scheme}")
        for d, v in out[scheme].items():
            pk = v["picked"]
            m = v["methods"][pk] if pk else None
            print(f"  {d:12} picked {pk} τ={m['tau'] if m else None}  test {_fmt(m['test'] if m else None)}")
            for k, x in v["methods"].items():
                print(f"      {k:20} τ={x['tau']}  {_fmt(x['test'])}")
    print("\n== transfer (source rule -> target test)")
    for src, v in out["transfer"].items():
        print(f"  {src:12} {v['rule']}")
        for d, m in v["targets"].items():
            print(f"      -> {d:12} {_fmt(m)}")
    print("\n== fixed (no tuning, test)")
    for rule, v in out["fixed"].items():
        print(f"  {rule}")
        for d, m in v.items():
            print(f"      {d:12} {_fmt(m)}")
    print("\n== calib (test, primary 1-10 grade: error rate, n)")
    for d, v in out["calib"].items():
        c = v["test"]["primary"]
        print(f"  {d:12} " + "  ".join(f"{g}:{c[g]['err'] / c[g]['n'] * 100:.1f}%/{c[g]['n']}" for g in sorted(c)))


def main():
    out = analyze(load())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "generalize.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    _print(out)
    return out


if __name__ == "__main__":
    main()
