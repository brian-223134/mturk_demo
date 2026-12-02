"""Method selection under the miss-rate criterion (suggested in the 12-02 review; no API calls).

Criterion: miss rate = labels that should go to a person but were kept by the AI / all labels (the red cell of the
2x2, as a share of the whole task) < 1%. Among the methods that meet it, pick the one with the lowest leak rate
(wrong among AI-kept labels). Everything is chosen on train; test is scored once.

Two scopes for the 1%: every task on its own ("task"), or pooled per dataset, A and B ("dataset",
the user's decision (7) on 12-01). tau per method = the lowest tau that meets the criterion (keeps the most).

  PYTHONPATH=. .venv/bin/python -m sb.select_miss      # -> runs/multi/select_miss.json
"""
import json

from . import e1
from .common import DS_A, DS_B, GROUND_TASKS, RATING_TASKS, RUNS, TASKS

TARGET = 0.01
DATASETS = {DS_A["name"]: GROUND_TASKS, DS_B["name"]: RATING_TASKS}
OUT = RUNS / "multi" / "select_miss.json"


def _mc_ok(r, cut):
    """The local checker agrees with the AI label; tasks without checker scores (dataset B) pass."""
    if r.get("mc") is None:
        return r.get("task") not in GROUND_TASKS
    return (r["mc"] >= cut) == r["preds"][0]


def methods(with_mc):
    m = {
        "p_g5_ge": ("주 모델 1–5 ≥ τ", range(1, 6), lambda r, t: r["g5"] is not None and r["g5"] >= t),
        "p_g10_ge": ("주 모델 1–10 ≥ τ", range(1, 11), lambda r, t: r["g10"][0] is not None and r["g10"][0] >= t),
    }
    for k in ("all_ge", "unan_all_ge", "unan_sum_ge", "unan_all_ge_lp999"):
        grid, keep = e1.RULES[k]
        m[k] = ({"all_ge": "세 모델 모두 ≥ τ (1–10)", "unan_all_ge": "만장일치 + 모두 ≥ τ",
                 "unan_sum_ge": "만장일치 + 등급 합 ≥ τ", "unan_all_ge_lp999": "만장일치 + 모두 ≥ τ + logprob > 0.999"}[k],
                grid, keep)
    if with_mc:
        for cut in (0.5, 0.98):
            base = e1.RULES["unan_sum_ge"][1]
            m[f"unan_sum_ge_mc{cut}"] = (f"만장일치 + 등급 합 ≥ τ + 검증 모델 동의 (cut {cut})", range(3, 31),
                                         lambda r, t, cut=cut, base=base: base(r, t) and _mc_ok(r, cut))
    return m


def miss(c):
    n = sum(c.values())
    return c["fk"] / n if n else None


def pooled(cs):
    out = {"tk": 0, "ts": 0, "fs": 0, "fk": 0}
    for c in cs:
        for k in out:
            out[k] += c[k]
    return out


def meets(cells_by_task, scope, target=TARGET):
    if scope == "task":
        return all(miss(c) < target for c in cells_by_task.values())
    return all(miss(pooled([cells_by_task[t] for t in ts if t in cells_by_task])) < target for ts in DATASETS.values())


def evaluate(data, ms, scope):
    """data: {split: {task: rows}}. -> {method: {tau, train, test}} with tau None when nothing meets the criterion."""
    res = {}
    for key, (label, grid, keep) in ms.items():
        tab = {s: {t: {tau: e1.cells(rs, lambda r, tau=tau: keep(r, tau)) for tau in grid} for t, rs in d.items()}
               for s, d in data.items()}
        tau = next((tau for tau in grid if meets({t: tab["train"][t][tau] for t in tab["train"]}, scope)), None)
        res[key] = {"label": label, "tau": tau,
                    **({s: {t: tab[s][t][tau] for t in tab[s]} for s in tab} if tau is not None else {})}
    return res


def wilson_upper(err, n, z=1.645):
    """One-sided 95% upper bound of an error rate (Wilson). n = 0 -> 1.0."""
    if n == 0:
        return 1.0
    p = err / n
    return min(1.0, (p + z * z / (2 * n) + z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5) / (1 + z * z / n))


def pick(res):
    """Among methods meeting the criterion, the lowest pooled train leak. Ranked by the 95% upper bound of the
    leak, so a method that keeps only a handful of labels (point leak 0%) does not win; ties -> more kept."""
    ok = {k: v for k, v in res.items()
          if v["tau"] is not None and sum(c["tk"] + c["fk"] for c in v["train"].values()) > 0}   # keeping nothing is no method
    if not ok:
        return None

    def key(k):
        c = pooled(ok[k]["train"].values())
        return (wilson_upper(c["fk"], c["tk"] + c["fk"]), -(c["tk"] + c["fk"]))
    return min(ok, key=key)


def load():
    from . import e2
    data = {}
    for s in ("train", "test"):
        data[s] = {}
        for t in TASKS:
            try:
                rs = e2.load(t, s) if t in GROUND_TASKS else e1.rows(t, s)
            except FileNotFoundError:
                rs = e1.rows(t, s)
                for r in rs:
                    r["mc"] = None
            for r in rs:
                r["task"] = t
            data[s][t] = rs
    with_mc = all((e2.OUT / f"scores_{t}_{s}.jsonl").exists() for t in GROUND_TASKS for s in ("train", "test"))
    return data, with_mc


def main():
    data, with_mc = load()
    ms = methods(with_mc)
    out = {"target": TARGET, "with_checker": with_mc}
    for scope in ("task", "dataset"):
        res = evaluate(data, ms, scope)
        out[scope] = {"methods": res, "picked": pick(res)}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    for scope in ("task", "dataset"):
        print(f"== scope={scope}  picked={out[scope]['picked']}")
        for k, v in out[scope]["methods"].items():
            if v["tau"] is None:
                print(f"   {v['label']:42} τ=None")
                continue
            line = f"   {v['label']:42} τ={v['tau']:>2}"
            for s in ("train", "test"):
                for name, ts in DATASETS.items():
                    c = pooled([v[s][t] for t in ts])
                    lk = e1.leak(c)
                    line += (f" | {s} {name[:3]} miss {miss(c) * 100:.2f}% leak {'-' if lk is None else f'{lk * 100:.1f}%'}"
                             f" send {(c['ts'] + c['fs']) / sum(c.values()) * 100:.0f}%")
            print(line)
    return out


if __name__ == "__main__":
    main()
