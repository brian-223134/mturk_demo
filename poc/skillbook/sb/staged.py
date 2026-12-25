"""Staged human verification: how many human labels does an item need? (no API calls)

The routing rule decides AI or person. A person here means several raters (three in most datasets). This replays the
stored ratings one rater at a time, over every order of the raters, and stops early:

  full       every rater labels every item
  now        both labelers at 10 -> the AI label, everything else goes to every rater (the current rule)
  stop       no AI: stop when one label has a strict majority of the item's raters (cannot change the final label)
  now+stop   the current rule, then "stop" for what is sent
  check      both labelers at tau or more with the same label: one rater labels without seeing the AI label, and the
             item is accepted if that label equals the AI's. Otherwise, and for every other item, "stop"
  now+check  both at 10 -> the AI label, then "check"

Same definition for every dataset: no task, dimension or label feature, one tau for all. tau is the lowest one for
which the final labels are wrong in less than 1% of ALL units in EVERY dataset on train (every higher tau also
passing). Then the policies are scored on test. Final wrong = the final label is not the gold of all raters. It counts
the AI-only labels (the routing miss) and the early accepts.

Two checks that the numbers need:
  random     the same number of items picked at random instead of by confidence (same accept rule): what the
             confidence adds
  rest       among accepted items, how often the raters who were not asked give the accepted label, next to how often
             two raters agree on the same items. The gold contains the rater who was asked, so "final wrong" flatters.

Datasets with one human label per item are left out (nothing to stage).

  PYTHONPATH=. .venv/bin/python -m sb.staged <candidate key>      # -> runs/cand/<key>_staged.json
"""
import json
import sys
from collections import Counter
from functools import lru_cache
from itertools import permutations

import numpy as np

from . import cand, e1, ext
from .common import DS_B, PRIMARY, RATING_TASKS

TARGET = 0.01
TAUS = tuple(range(10, 0, -1))
BOOT = 1000


def majority(xs, k):
    """The label more than half of k raters gave, or None."""
    (v, n), = Counter(xs).most_common(1)
    return v if n * 2 > k else None


@lru_cache(maxsize=None)
def replay(xs, ai, gated):
    """Mean over every rater order. -> (human labels, share of orders accepted on the AI's agreement).
    Only such an accept can differ from the gold; "stop" returns the majority or uses every rater."""
    k = len(xs)
    labels = accepted = n = 0
    for p in permutations(xs):
        n += 1
        if gated and p[0] == ai:
            labels += 1
            accepted += 1
            continue
        labels += next((i for i in range(1, k + 1) if majority(p[:i], k) is not None), k)
    return labels / n, accepted / n


def grades(r, keys):
    return [r["g10"][k] for k in keys]


def both(r, keys, tau):
    return all(g is not None and g >= tau for g in grades(r, keys))


def gate(r, keys, tau):
    return both(r, keys, tau) and len({str(r["preds"][k]) for k in keys}) == 1


def outcome(r, keys, policy, tau=None, gated=None):
    """-> (AI only, human labels, share of the unit's outcomes that are wrong, share accepted after one rater)"""
    xs = tuple(r["ratings"])
    ai = r["preds"][keys[0]]
    bad = float(ai != r["gold"])
    if policy.startswith("now") and both(r, keys, cand.TAU):
        return 1.0, 0.0, bad, 0.0
    if policy in ("full", "now"):
        return 0.0, float(len(xs)), 0.0, 0.0
    if gated is None:
        gated = policy.endswith("check") and gate(r, keys, tau)
    lab, acc = replay(xs, ai, bool(gated))
    return 0.0, lab, acc * bad, acc


def summarize(rows, keys, policy, tau=None, boot=0):
    o = np.array([outcome(r, keys, policy, tau) for r in rows])
    out = {"n": len(rows), "ai_only": o[:, 0].mean(), "sent": 1 - o[:, 0].mean(), "labels": o[:, 1].mean(),
           "wrong": o[:, 2].mean(), "miss": (o[:, 0] * o[:, 2]).mean(), "accepted": o[:, 3].mean()}
    if boot:
        g = {x: i for i, x in enumerate(dict.fromkeys(r["uid"][0] for r in rows))}
        idx = np.array([g[r["uid"][0]] for r in rows])
        n, w = np.bincount(idx).astype(float), np.bincount(idx, weights=o[:, 2])
        pick = np.random.default_rng(0).integers(0, len(n), (boot, len(n)))
        out["wrong_ci95"] = np.quantile(w[pick].sum(1) / n[pick].sum(1), [.025, .975]).tolist()
    return {k: v if isinstance(v, (int, list)) else float(v) for k, v in out.items()}


def choose_tau(data, keys, policy):
    """The lowest common tau with every dataset below TARGET, going down from 10 and stopping at the first failure."""
    best = None
    for t in TAUS:
        if any(summarize(rs, keys, policy, t)["wrong"] >= TARGET for rs in data.values()):
            break
        best = t
    return best


def random_gate(rows, keys, policy, tau):
    """Expected labels and wrong when as many of the sent items are gated at random."""
    rest = [r for r in rows if not (policy.startswith("now") and both(r, keys, cand.TAU))]
    share = sum(gate(r, keys, tau) for r in rest) / max(len(rest), 1)
    lab = wrong = 0.0
    for r in rows:
        ai_only, l1, w1, _ = outcome(r, keys, policy, tau, gated=True)
        _, l0, w0, _ = outcome(r, keys, policy, tau, gated=False)
        p = 0.0 if ai_only else share
        lab += p * l1 + (1 - p) * l0
        wrong += p * w1 + (1 - p) * w0
    return {"gated": share * len(rest), "labels": lab / len(rows), "wrong": wrong / len(rows)}


def rest_agreement(rows, keys, policy, tau):
    """Accepted after one rater: do the raters who were not asked give the same label? Next to the rater-rater rate."""
    hit = tot = pair = pairs = 0
    for r in rows:
        xs, ai = r["ratings"], r["preds"][keys[0]]
        if len(xs) < 2 or (policy.startswith("now") and both(r, keys, cand.TAU)) or not gate(r, keys, tau):
            continue
        k, m = len(xs), sum(x == ai for x in xs)
        hit += m * (m - 1) / (k - 1)
        tot += m
        pair += sum(c * (c - 1) for c in Counter(xs).values()) / (k - 1)
        pairs += k
    return {"accepted_then_rest": hit / tot if tot else None, "rater_rater": pair / pairs if pairs else None}


def load(key, split):
    """{dataset: rows with "ratings"}, for the datasets that have several raters."""
    data = cand.load_tasks(key, split)
    out = {}
    for d, v in data.items():
        if d == DS_B["name"]:
            find = {(t, *uid): x for t in RATING_TASKS for uid, x in e1.ratings(t, split).items()}
        elif d in ext.DATASETS:
            find = {(r["dim"], *r["uid"]): r["unit"]["ratings"] for r in ext.rows(d, split)}
        else:
            continue
        out[d] = [{**r, "ratings": [x for x in find[(t, *r["uid"])] if x is not None]} for t, rs in v.items() for r in rs]
    return out


def main(key):
    keys = [PRIMARY, key]
    train = load(key, "train")
    taus = {p: choose_tau(train, keys, p) for p in ("check", "now+check")}
    res = {"labelers": keys, "target": TARGET, "tau": taus,
           "train_grid": {p: {t: {d: summarize(rs, keys, p, t) for d, rs in train.items()} for t in TAUS}
                          for p in taus}}
    for split, data in (("train", train), ("test", load(key, "test"))):
        res[split] = {}
        for p in ("full", "now", "stop", "now+stop", "check", "now+check"):
            t = taus.get(p)
            if p in taus and t is None:
                continue
            res[split][p] = {d: summarize(rs, keys, p, t, BOOT) for d, rs in data.items()}
            if p in taus:
                for d, rs in data.items():
                    res[split][p][d].update(random=random_gate(rs, keys, p, t), rest=rest_agreement(rs, keys, p, t))
    cand.OUT.mkdir(parents=True, exist_ok=True)
    (cand.OUT / f"{key}_staged.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print("tau chosen on train:", taus)
    for p, g in res["train_grid"].items():
        for t in TAUS[:5]:
            print(f"  train {p:9} tau {t:2}  " + "  ".join(f"{d} {m['wrong']:.2%}/{m['labels']:.2f}" for d, m in g[t].items()))
    for split in ("train", "test"):
        for p, v in res[split].items():
            for d, m in v.items():
                x = ""
                if "random" in m:
                    q = m["rest"]
                    x = (f" | random {m['random']['wrong']:.2%}/{m['random']['labels']:.2f} | rest "
                         + " vs rater-rater ".join("-" if a is None else f"{a:.1%}" for a in q.values()))
                print(f"{split:5} {p:9} {d:11} n={m['n']:6} sent {m['sent']:.1%} labels {m['labels']:.2f} miss {m['miss']:.2%} "
                      f"wrong {m['wrong']:.2%} [{m['wrong_ci95'][0]:.2%}, {m['wrong_ci95'][1]:.2%}] accepted {m['accepted']:.1%}{x}")
    return res


if __name__ == "__main__":
    main(sys.argv[1])
