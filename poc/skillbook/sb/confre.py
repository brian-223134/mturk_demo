"""Re-analysis of the confidence study from saved runs only (no API calls). 2026-11-18.

  PYTHONPATH=. .venv/bin/python -m sb.confre > runs/confx/reanalysis.txt

Reads runs/labels (labels, logprobs, turn-2 confidence), the test labels and runs/confx/{test_scores,tau_train}.json.
Prints the tables behind REPORT_confidence.md. Condition names: C = markdown skillbook + logprob,
D5 = generic 1-5, R5 = rubric 1-5, E5 = rubric + case notes 1-5, Ebin = rubric + notes true/false,
A / B5 = no skillbook (logprob / generic 1-5). "X+lp" = grade + 0.2 * logprob (vblp).
"""
import json
import math
from collections import Counter

import numpy as np
from scipy.stats import rankdata, spearmanr

from . import confan, confx
from .common import DS_A, DS_B, GROUND_TASKS, RATING_TASKS, T, TASKS

CONDS = ["A", "C", "E5", "D5", "Ebin", "R5", "B5"]
BOOT = 1000


def load(split):
    out = {}
    for t in TASKS:
        sp = confan.worker_spread(t, split) if t not in GROUND_TASKS else {}
        for c in CONDS:
            rows = confan.tab(t, split, c)
            out[t, c] = {
                "ok": np.array([int(x["pred"] == x["gold"]) for x in rows]),
                "pred": [x["pred"] for x in rows], "gold": [x["gold"] for x in rows],
                "lp": np.array([x["lp"] for x in rows], float),
                "vb": np.array([(x.get("vb") or 0.0) if confx.CONDS[c][1] else 0.0 for x in rows], float),
                "call": np.array([x["call_id"] for x in rows]),
                "sp": np.array([sp.get((x["call_id"], x["i"]), 0) for x in rows]),
            }
    return out


def auroc(ok, s):
    n1 = ok.sum(); n0 = len(ok) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    return (rankdata(s)[ok == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)


def wilson(k, n, z=1.96):
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def score(D, t, name):
    """name like 'C.lp', 'E5.vb', 'E5.vblp' -> (ok, score)"""
    c, m = name.split(".")
    d = D[t, c]
    return d["ok"], d["lp"] if m == "lp" else d["vb"] if m == "vb" else d["vb"] + 0.2 * d["lp"]


def grade(vb):
    return np.rint(vb * 4 + 1).astype(int)


def main():
    te, tr = load("test"), load("train")
    T = json.loads((confx.OUT / "test_scores.json").read_text())
    rng = np.random.default_rng(0)

    print("== 1. units and label accuracy (unit level): w/o. (A) -> w. markdown skillbook (C)")
    for t in TASKS:
        print(f"  {t:22} train n={len(tr[t, 'C']['ok']):5} {tr[t, 'A']['ok'].mean():.3f} -> {tr[t, 'C']['ok'].mean():.3f}"
              f" | test n={len(te[t, 'C']['ok']):5} {te[t, 'A']['ok'].mean():.3f} -> {te[t, 'C']['ok'].mean():.3f}")

    print("\n== 2. grade distribution on test (share of units)")
    for c in ("E5", "R5", "D5", "B5"):
        for t in TASKS:
            g = Counter(grade(te[t, c]["vb"]).tolist()); n = len(te[t, c]["ok"])
            print(f"  {c:3} {t:22} " + " ".join(f"{k}:{g.get(k, 0) / n:6.1%}" for k in (1, 2, 3, 4, 5)))
    print("  binary (Ebin): share true, accuracy when true / false")
    for t in TASKS:
        d = te[t, "Ebin"]; tru = d["vb"] == 1
        print(f"  {t:22} true={tru.mean():6.1%} acc|true={d['ok'][tru].mean():.3f} (n={tru.sum()}) acc|false={d['ok'][~tru].mean():.3f} (n={(~tru).sum()})")

    print("\n== 3. accuracy by grade, 95% Wilson CI; then the 3->4 gap with bootstrap CI")
    for c in ("E5", "R5", "D5", "B5"):
        for name, D in (("test", te), ("train", tr)):
            pool = {DS_A["name"]: Counter(), DS_B["name"]: Counter()}
            for t in TASKS:
                g = grade(D[t, c]["vb"]); ok = D[t, c]["ok"]; cells = []
                for k in (2, 3, 4, 5):
                    m = g == k; n = int(m.sum()); s = int(ok[m].sum())
                    ds = DS_A["name"] if t in GROUND_TASKS else DS_B["name"]
                    pool[ds][k, "n"] += n; pool[ds][k, "s"] += s
                    cells.append(f"{k}: -" if not n else f"{k}: {s / n:.2f} [{wilson(s, n)[0]:.2f},{wilson(s, n)[1]:.2f}] n={n}")
                print(f"  {c:3} {name:5} {t:22} " + " | ".join(cells))
            for ds, p in pool.items():
                print(f"  {c:3} {name:5} {ds:22} " + " | ".join(
                    f"{k}: {p[k, 's'] / p[k, 'n']:.2f} n={p[k, 'n']}" if p[k, "n"] else f"{k}: -" for k in (2, 3, 4, 5)))
    for c in ("E5", "R5", "D5"):
        for t in TASKS + [DS_A["name"], DS_B["name"]]:
            ts = GROUND_TASKS if t == DS_A["name"] else RATING_TASKS if t == DS_B["name"] else [t]
            ok = np.concatenate([te[x, c]["ok"] for x in ts]); g = np.concatenate([grade(te[x, c]["vb"]) for x in ts])
            a, b = ok[g == 4], ok[g == 3]
            if len(b) < 5:
                print(f"  gap {c} {t:22} grade 3 has n<5"); continue
            bs = [a[rng.integers(0, len(a), len(a))].mean() - b[rng.integers(0, len(b), len(b))].mean() for _ in range(BOOT)]
            print(f"  gap {c} {t:22} {a.mean() - b.mean():+.3f} [{np.percentile(bs, 2.5):+.3f},{np.percentile(bs, 97.5):+.3f}]")

    print("\n== 4. thresholds on grades (test): request rate / kept accuracy / routing accuracy / share of errors caught")
    for c in ("E5", "R5", "D5"):
        for t in TASKS:
            d = te[t, c]; ok = d["ok"]; g = grade(d["vb"]); cells = [f"none: {ok.mean():.3f}"]
            for k in (3, 4, 5):
                keep = g >= k; err = ok == 0
                cells.append(f"tau{k}: req={1 - keep.mean():.3f} kept={ok[keep].mean() if keep.any() else float('nan'):.3f} "
                             f"racc={(keep == (ok == 1)).mean():.3f} caught={(~keep & err).sum() / err.sum():.3f}")
            print(f"  {c:3} {t:22} " + " | ".join(cells))

    print("\n== 5. AUROC on test: official scorer values (confidence rounded to 6 decimals, as submitted)")
    cols = [("A", "lp"), ("B5", "vb"), ("B5", "vblp"), ("C", "lp"), ("D5", "vb"), ("R5", "vb"), ("E5", "vb"), ("Ebin", "vb"),
            ("D5", "vblp"), ("R5", "vblp"), ("E5", "vblp")]
    print(f"  {'':22} " + " ".join(f"{c + '.' + m:>8}" for c, m in cols))
    for t in TASKS:
        print(f"  {t:22} " + " ".join(f"{T[f'{t}/{c}/{m}']['official']['auroc']:8.3f}" for c, m in cols))

    print("\n== 6. paired bootstrap of AUROC differences on test (unrounded confidence): by unit and by call (cluster)")
    pairs = [("E5.vb", "D5.vb"), ("R5.vb", "D5.vb"), ("E5.vb", "R5.vb"), ("E5.vb", "Ebin.vb"), ("E5.vb", "C.lp"), ("D5.vb", "C.lp"),
             ("E5.vblp", "C.lp"), ("D5.vblp", "C.lp"), ("R5.vblp", "C.lp"), ("E5.vblp", "D5.vblp"), ("E5.vblp", "R5.vblp"),
             ("B5.vblp", "A.lp")]
    for t in TASKS:
        call = te[t, "C"]["call"]; n = len(call)
        _, inv = np.unique(call, return_inverse=True)
        members = [np.where(inv == i)[0] for i in range(inv.max() + 1)]
        iu = [rng.integers(0, n, n) for _ in range(BOOT)]
        ic = [np.concatenate([members[j] for j in rng.integers(0, len(members), len(members))]) for _ in range(BOOT)]
        for a, b in pairs:
            (oa, sa), (ob, sb) = score(te, t, a), score(te, t, b)
            cis = []
            for idx in (iu, ic):
                ds = np.array([auroc(oa[i], sa[i]) - auroc(ob[i], sb[i]) for i in idx]); ds = ds[~np.isnan(ds)]
                lo, hi = np.percentile(ds, 2.5), np.percentile(ds, 97.5)
                cis.append(f"[{lo:+.3f},{hi:+.3f}]{'*' if lo > 0 or hi < 0 else ' '}")
            print(f"  {t:22} {a:8} - {b:8} {auroc(oa, sa) - auroc(ob, sb):+.3f} unit{cis[0]} call{cis[1]}", flush=True)

    print("\n== 7. fixed request rate (lowest confidence first): share of errors caught (accuracy after routing)")
    names = ["A.lp", "C.lp", "D5.vblp", "R5.vblp", "E5.vblp"]
    for rate in (0.1, 0.2, 0.3):
        print(f"  request {rate:.0%}: " + " ".join(f"{x:>15}" for x in names))
        for t in TASKS:
            cells = []
            for nm in names:
                ok, s = score(te, t, nm); n = len(ok); send = np.zeros(n, bool)
                send[np.argsort(s, kind="stable")[: int(round(rate * n))]] = True
                err = ok == 0
                cells.append(f"{(send & err).sum() / err.sum():6.1%} ({1 - (~send & err).sum() / n:.3f})")
            print(f"  {t:22} " + " ".join(cells))

    print("\n== 8. worker agreement (dataset B, test): Spearman(confidence, max-min of the three ratings), bootstrap CI")
    for t in RATING_TASKS:
        sp = te[t, "C"]["sp"]; b = np.minimum(sp, 2)
        print(f"  {t}: n by spread 0/1/2+ = {[int((b == k).sum()) for k in (0, 1, 2)]}, AI accuracy = {[round(float(te[t, 'C']['ok'][b == k].mean()), 3) for k in (0, 1, 2)]}")
        for nm in ("C.lp", "D5.vb", "R5.vb", "E5.vb"):
            _, s = score(te, t, nm); n = len(s)
            bs = [spearmanr(s[i], sp[i]).statistic for i in (rng.integers(0, n, n) for _ in range(BOOT))]
            extra = "" if nm == "C.lp" else f" share grade<=3 = {[round(float((grade(s)[b == k] <= 3).mean()), 3) for k in (0, 1, 2)]}"
            print(f"    {nm:6} mean = {[round(float(s[b == k].mean()), 3) for k in (0, 1, 2)]} rho = {spearmanr(s, sp).statistic:+.3f} "
                  f"[{np.percentile(bs, 2.5):+.3f},{np.percentile(bs, 97.5):+.3f}]{extra}")

    print("\n== 9. task b3, grade 5 on test: (predicted, human median) pairs")
    for c in ("E5", "R5", "D5", "B5"):
        d = te[T["b3"], c]; m = grade(d["vb"]) == 5
        pg = Counter((p, g) for p, g, k in zip(d["pred"], d["gold"], m) if k)
        print(f"  {c:3} n={m.sum()} acc={d['ok'][m].mean():.3f} {pg.most_common(8)}")
    d = te[T["b3"], "C"]
    print("  w. skillbook, accuracy by predicted score:",
          {p: (round(float(np.mean([o for o, q in zip(d['ok'], d['pred']) if q == p])), 2), d["pred"].count(p)) for p in (1, 2, 3, 4, 5)},
          "human median counts:", sorted(Counter(d["gold"]).items()))

    print("\n== 10. dataset B test (E5): distance between the AI label and the human median, by grade")
    for t in RATING_TASKS:
        d = te[t, "E5"]; g = grade(d["vb"]); dist = np.array([abs(p - q) for p, q in zip(d["pred"], d["gold"])])
        for k in (3, 4, 5):
            m = g == k
            if m.sum() >= 20:
                print(f"  {t:10} grade {k} n={m.sum():4} exact={np.mean(dist[m] == 0):.2f} off by 1={np.mean(dist[m] == 1):.2f} off by 2+={np.mean(dist[m] >= 2):.2f}")

    print("\n== 11. is each level justified? (E5, R5, D5 on test) adjacent gaps, trend test, share on each side of a cut")
    from scipy.stats import norm
    rng2 = np.random.default_rng(11)

    def trend(ok, g):
        """Cochran-Armitage trend test of accuracy over grades (scores = grade). -> z, two-sided p"""
        p = ok.mean(); N = len(ok)
        num = sum(k * (ok[g == k].sum() - (g == k).sum() * p) for k in np.unique(g))
        var = p * (1 - p) * (sum((g == k).sum() * k * k for k in np.unique(g)) - sum((g == k).sum() * k for k in np.unique(g)) ** 2 / N)
        z = num / math.sqrt(var) if var > 0 else float("nan")
        return z, 2 * (1 - norm.cdf(abs(z)))

    for c in ("E5", "R5", "D5"):
        for t in TASKS + [DS_A["name"], DS_B["name"]]:
            ts = GROUND_TASKS if t == DS_A["name"] else RATING_TASKS if t == DS_B["name"] else [t]
            ok = np.concatenate([te[x, c]["ok"] for x in ts]); g = np.concatenate([grade(te[x, c]["vb"]) for x in ts])
            cells = []
            for lo, hi in ((3, 4), (4, 5)):
                a, b = ok[g == hi], ok[g == lo]
                if len(a) < 10 or len(b) < 10:
                    cells.append(f"{lo}->{hi}: n<10 ({len(b)},{len(a)})"); continue
                bs = [a[rng2.integers(0, len(a), len(a))].mean() - b[rng2.integers(0, len(b), len(b))].mean() for _ in range(BOOT)]
                cells.append(f"{lo}->{hi}: {a.mean() - b.mean():+.3f} [{np.percentile(bs, 2.5):+.3f},{np.percentile(bs, 97.5):+.3f}]")
            z, p = trend(ok, g)
            sides = " ".join(f"<{k}:{(g < k).mean():.3f}" for k in (4, 5))
            print(f"  {c:3} {t:22} " + " | ".join(cells) + f" | trend z={z:+.2f} p={p:.2g} | share below cut {sides}")


if __name__ == "__main__":
    main()
