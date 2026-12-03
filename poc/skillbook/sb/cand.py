"""A candidate labeler beside the configured ones (12-03).

Question: does one more labeler filter out the primary labeler's wrong grade-10 labels better than the two others do?
The candidate runs the same two turns as they do (Skillbook labels, then the 1-10 rubric). It is configured under
"candidates" in models.local.json and never joins LABELERS, so the three-labeler results stay as they are.

Combinations are compared on train only. The combination kept from that comparison is FINAL (primary + candidate,
both at 10), fixed on 12-03 before the candidate's test run; on test only this one is scored.

  ./run_cand_env.sh probe <key> [--providers p1 p2]    # raw calls: is reasoning really off, JSON, logprobs, cost
  ./run_cand_env.sh run <key> --split train|test       # every dataset
  PYTHONPATH=. .venv/bin/python -m sb.cand compare <key>   # no API calls -> runs/cand/<key>_train.json
  PYTHONPATH=. .venv/bin/python -m sb.cand final <key>     # no API calls -> runs/cand/<key>_final.json
"""
import json
from itertools import combinations

from . import confx, e1, ext, llm, multi, multi10, render
from . import labels as L
from . import select_miss as S
from .common import _MODELS, DS_A, DS_B, GROUND_TASKS, LABEL_BASE, PRIMARY, RATING_TASKS, RUNS, TASKS, env, read_jsonl, units

OUT = RUNS / "cand"
SPLIT = "train"          # combinations are compared here, never on test
TAU = 10


def register(key):
    """Make the candidate callable by the existing runners. KEYS (the labelers that are scored) do not change."""
    cfg = {**_MODELS["candidates"][key], **LABEL_BASE}
    for settings in (multi.MODELS, multi10.SETTINGS, ext.SETTINGS):
        settings[key] = cfg
    ext.COND = "S"                       # public datasets: the condition with the Skillbook
    return cfg


########## probe ##########

def _post(messages, settings, tag):
    """One uncached call that keeps the whole message (llm.chat drops the reasoning text)."""
    if llm.total_spent() >= llm.BUDGET_USD:
        raise llm.BudgetExceeded(f"budget ${llm.BUDGET_USD:.2f} reached")
    r = llm.client().post(llm.URL, json={**settings, "messages": messages},
                          headers={"Authorization": f"Bearer {env('OPENROUTER_KEY')}", "X-Title": "skillbook-poc"})
    d = r.json()
    if r.status_code != 200 or "error" in d:
        return {"error": f"HTTP {r.status_code}: {str(d.get('error'))[:300]}", "content": ""}
    u, ch = d.get("usage") or {}, d["choices"][0]
    rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens")
    llm.log_usage(tag, {"usage": {**{k: u.get(k) for k in ("prompt_tokens", "completion_tokens", "cost")},
                                  "reasoning_tokens": rt,
                                  "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens")},
                        "provider": d.get("provider")})
    m = ch.get("message") or {}
    return {"error": None, "content": m.get("content") or "", "reasoning_text": len(m.get("reasoning") or ""),
            "reasoning_tokens": rt, "completion_tokens": u.get("completion_tokens"), "prompt_tokens": u.get("prompt_tokens"),
            "cost": u.get("cost"), "provider": d.get("provider"), "finish": ch.get("finish_reason"),
            "logprobs": len((ch.get("logprobs") or {}).get("content") or [])}


def probe(key, providers=None):
    cfg = register(key)
    items = []
    for task in (TASKS[0], TASKS[2], RATING_TASKS[0]):
        u = units(task, SPLIT)[0]
        c = render.calls(task, u)[0]
        items.append((task, confx.prompt(c, confx.rules_for(task, True), None),
                      lambda raw, c=c, u=u: multi10.turn2(c, u, L.parse(c, u, raw)[0])))
    for ds in ("frank", "helpsteer2"):
        c = ext.calls(ds, SPLIT)[0]
        items.append((ds, ext.prompt1(ds, c, ext.rules_now(ds)),
                      lambda raw, ds=ds, c=c: ext.prompt2(ds, c, ext.parse1(ds, c, raw))))
    res = []
    for pv in providers or cfg["provider"]["order"]:
        s = {**cfg, "provider": {**cfg["provider"], "order": [pv]}}
        for name, p1, turn2 in items:
            a = _post([{"role": "user", "content": p1}], s, f"cand/probe/{key}/{name}")
            res.append({"order": pv, "item": name, "turn": 1, **a})
            if a["content"]:
                b = _post([{"role": "user", "content": p1}, {"role": "assistant", "content": a["content"]},
                           {"role": "user", "content": turn2(a["content"])}], s, f"cand/probe/{key}/{name}")
                res.append({"order": pv, "item": name, "turn": 2, **b})
        on = _post([{"role": "user", "content": items[0][1]}], {**s, "reasoning": {"enabled": True}},
                   f"cand/probe/{key}/reasoning-on")
        res.append({"order": pv, "item": items[0][0] + " (reasoning ON, contrast)", "turn": 1, **on})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{key}_probe.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for r in res:
        print({k: (v[:110] if isinstance(v, str) else v) for k, v in r.items()})
    print(f"probe cost ${sum(r.get('cost') or 0 for r in res):.4f}, spent so far ${llm.total_spent():.2f}")


########## run ##########

def run(key, split):
    register(key)
    multi10.run(split, [key], TASKS)
    for ds in ext.DATASETS:
        ext.label(ds, split, key)
        ext.conf(ds, split, key)
    print(f"spent so far ${llm.total_spent():.2f}")


########## comparison (no API calls) ##########

def filter_table(rows, keys):
    """rows: {gold, preds: {key: label}, g10: {key: grade}}; keys[0] is the primary labeler.
    Every set of labelers that has the primary one: labels kept when all of the set give 10, and the wrong ones."""
    out = {}
    for n in range(len(keys)):
        for others in combinations(keys[1:], n):
            ks = (keys[0], *others)
            kept = [r for r in rows if all(r["g10"][k] == 10 for k in ks)]
            wrong = sum(r["preds"][keys[0]] != r["gold"] for r in kept)
            out["+".join(ks)] = {"kept": len(kept), "wrong": wrong, "miss": wrong / len(rows)}
    return out


def alone_table(rows, keys):
    """Each labeler by itself: accuracy, missing grades, share of 10s, and miss if its own label is kept at 10."""
    out = {}
    for k in keys:
        kept = [r for r in rows if r["g10"][k] == 10]
        out[k] = {"acc": sum(r["preds"][k] == r["gold"] for r in rows) / len(rows),
                  "no_grade": sum(r["g10"][k] is None for r in rows), "share10": len(kept) / len(rows),
                  "miss": sum(r["preds"][k] != r["gold"] for r in kept) / len(rows)}
    return out


def _join(rows, key, found):
    """rows from the three-labeler tables + {uid: (pred, grade)} of the candidate."""
    ks = multi.KEYS
    return [{"uid": r["uid"], "dim": r.get("dim"), "gold": r["gold"], "preds": {**dict(zip(ks, r["preds"])), key: found.get(r["uid"], (None, None))[0]},
             "g10": {**dict(zip(ks, r["g10"])), key: found.get(r["uid"], (None, None))[1]}} for r in rows]


def load_tasks(key, split):
    """-> {dataset: {task or dimension: rows}}, gold as in the main results."""
    register(key)
    sm, _ = S.load()
    data = {}
    for name, ts in ((DS_A["name"], GROUND_TASKS), (DS_B["name"], RATING_TASKS)):
        data[name] = {}
        for t in ts:
            tab = multi10.unit_table(t, split, key)
            data[name][t] = _join(sm[split][t], key, {uid: (x["pred"], x["grade"]) for uid, x in tab.items()})
    for ds in ext.DATASETS:
        lab = {r["id"]: r["raw"] for r in read_jsonl(ext.OUT / f"LS_{key}" / f"{ds}_{split}.jsonl")}
        cf = {r["id"]: r["raw"] for r in read_jsonl(ext.OUT / f"CS_{key}" / f"{ds}_{split}.jsonl")}
        found = {}
        for c in ext.calls(ds, split):
            ps, gs = ext.parse1(ds, c, lab.get(c["id"]) or ""), ext.parse2(ds, c, cf.get(c["id"]) or "")
            found.update({(c["id"], i): pg for i, pg in enumerate(zip(ps, gs))})
        rs = ext.with_gold(ext.rows(ds, split), ds, next(iter(ext.gold_variants(ds))), "strict")
        data[ds] = {}
        for r in _join(rs, key, found):
            data[ds].setdefault(r["dim"], []).append(r)
    return data


def load(key):
    return {d: [r for rs in v.values() for r in rs] for d, v in load_tasks(key, SPLIT).items()}


def final_cells(rows, keys, tau=TAU):
    """2x2 of the fixed combination: kept by the AI when every labeler in keys gives tau or more (a missing grade
    goes to a person). The AI label is keys[0]'s."""
    return e1.cells([{"preds": [r["preds"][keys[0]]], "gold": r["gold"], "g10": [r["g10"][k] for k in keys]} for r in rows],
                    lambda r: all(g is not None and g >= tau for g in r["g10"]))


def final(key):
    res = {"labelers": [PRIMARY, key], "tau": TAU}
    for split in ("train", "test"):
        data = load_tasks(key, split)
        res[split] = {d: {t: final_cells(rs, [PRIMARY, key]) for t, rs in v.items()} for d, v in data.items()}
        res[f"no_grade_{split}"] = {d: sum(r["g10"][key] is None for rs in v.values() for r in rs) for d, v in data.items()}
    (OUT / f"{key}_final.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for split in ("train", "test"):
        for d, v in res[split].items():
            for t, c in [("ALL", S.pooled(v.values())), *v.items()]:
                n, k = sum(c.values()), c["tk"] + c["fk"]
                print(f"{split:5} {d:11} {t:22} n={n:6} {c}  miss {c['fk'] / n:.2%}  kept {k}  send {1 - k / n:.1%}")
    return res


def compare(key):
    keys = [*multi.KEYS, key]
    res = {d: {"n": len(rs), "alone": alone_table(rs, keys), "filter": filter_table(rs, keys)} for d, rs in load(key).items()}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{key}_{SPLIT}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for d, v in res.items():
        print(f"== {d} (train, n={v['n']})")
        for k, x in v["alone"].items():
            print(f"   {k:6} acc {x['acc']:.3f}  no grade {x['no_grade']:3}  10s {x['share10']:6.1%}  alone miss {x['miss']:.2%}")
        for k, x in v["filter"].items():
            print(f"      {k:22} kept {x['kept']:5}  wrong {x['wrong']:3}  miss {x['miss']:.2%}")
    return res


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="python -m sb.cand")
    sp = ap.add_subparsers(dest="cmd", required=True)
    for c in ("probe", "run", "compare", "final"):
        p = sp.add_parser(c); p.add_argument("key")
        if c == "run":
            p.add_argument("--split", required=True, choices=["train", "test"])
        if c == "probe":
            p.add_argument("--providers", nargs="*")
    a = ap.parse_args()
    if a.cmd == "probe":
        probe(a.key, a.providers)
    elif a.cmd == "run":
        run(a.key, a.split)
    else:
        {"compare": compare, "final": final}[a.cmd](a.key)


if __name__ == "__main__":
    main()
