"""Does the Playbook get better round by round on HealthFC, and does it matter which items the experts see? (12-24)

  v0       Playbook from the seed (50 items)
  round i  80 new items; the experts see 30 of them (label + explanation); one update of the Playbook on everything they have
           seen so far: edit -> relabel -> accept if it beats the current Playbook on those items, else repair, else keep
Arms:
  gate     20 items the label + reason rule would send to the experts, least certain first, + 10 random ones the AI would keep
           (the check of 12-24: rules learned only from uncertain items leave confident errors in place)
  random   30 random items of the round
  frozen   v0, never updated
Two repeats: rounds in the order r1..r5 and r5..r1, because one run depends on the order and on the generator.

Fixed before the run, on the holdout (300 items, used here for the first time):
  1  growth: accuracy of the primary labeler with v5 minus v0, gate arm, mean of the repeats; "grew" = 95% interval above 0
  2  choice: v5 of the gate arm minus v5 of the random arm, same way
  3  routing: labels kept by the label + reason rule at miss <= 1%, v0 against v5
The holdout never chooses a rule, a threshold or a stopping point.

  ./run_debate_env.sh grow run [--cap 5]     # paid; runs/hfc/grow.json
  ./run_debate_env.sh grow report
"""
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor

from . import debate, hfc, llm
from .common import PRIMARY, read_jsonl
from .debate import OUT
from .ext_book import _template, apply_edits, fill, numbered, show_skillbook
from .hfc_book import FOR_GENERATOR, GEN, MAX_GEN_USD, MAX_MIS, error_summary, labelled, pick_items, shown

TAG = "hfc/grow"
REVIEW, AUDIT, KEEP_AT = 30, 10, 8
REPEATS = {"a": list(debate.ROUNDS), "b": list(debate.ROUNDS)[::-1]}
SLOTS = threading.BoundedSemaphore(40)          # open calls over all arms


########## which items the experts see ##########

def choose_gate(records, rng, review=REVIEW, audit=AUDIT, t=KEEP_AT):
    """-> ids. Items the AI keeps are only checked at random; the rest goes to the experts, least certain first."""
    keep = {r["id"] for r in debate.kept(records, debate.COMPARED["reason"], t)}
    kept_ids = sorted(keep)
    checked = rng.sample(kept_ids, min(audit, len(kept_ids)))
    rest = [r for r in records if r["id"] not in keep]
    rng.shuffle(rest)                                                     # ties in random order
    rest.sort(key=lambda r: (debate._agree(r), sum(f["grade"] or 0 for f in r["first"].values())))
    asked = [r["id"] for r in rest[:review - len(checked)]]
    more = [i for i in kept_ids if i not in checked]                      # fewer uncertain items than places: check more
    return asked + checked + rng.sample(more, min(len(more), review - len(asked) - len(checked)))


def choose_random(items, rng, review=REVIEW):
    return rng.sample(sorted(x["id"] for x in items), review)


########## one update ##########

def update(rules, items, label_all, generate, seed):
    """One edit, and one repair when it does not help. -> (rules, log). The Playbook only changes when it scores better."""
    def score(p):
        return sum(a == x["gold"] for a, x in zip(p, items)) / len(items)
    old = label_all(rules, "now")
    log = {"n": len(items), "before": score(old), "tries": []}
    wrong, right = pick_items(items, old, seed)
    if not wrong:
        return rules, {**log, "after": log["before"], "accepted": None}
    prompt = fill(_template("skillbook_edit_prompt.md"), TASK_INSTRUCTIONS=hfc.INSTR + FOR_GENERATOR,
                  CURRENT_SKILLBOOK=show_skillbook(rules), ERROR_SUMMARY=error_summary(items, old),
                  MISLABELED_ITEMS=numbered([(i, labelled(items[i], old[i])) for i in wrong]),
                  CORRECT_ITEMS=numbered([(i, labelled(items[i], old[i])) for i in right], "C"), REJECTED_EDITS="(none)")
    base = rules
    for name in ("edit", "repair"):
        cand, _, _ = apply_edits(base, generate(prompt, name)["edits"])
        new = label_all(cand, name)
        log["tries"].append({"step": name, "score": score(new), "n_rules": len(cand)})
        if score(new) > log["before"]:
            return cand, {**log, "after": score(new), "accepted": name}
        fixed = [(i, labelled(x, new[i])) for i, x in enumerate(items) if old[i] != x["gold"] == new[i]]
        broken = [(i, shown(x, [f"label before: {old[i]}", f"label after: {new[i]}", f"expert label: {x['gold']}"]))
                  for i, x in enumerate(items) if old[i] == x["gold"] != new[i]]
        prompt = fill(_template("repair_prompt.md"), TASK_INSTRUCTIONS=hfc.INSTR + FOR_GENERATOR, SKILLBOOK=show_skillbook(cand),
                      FIXED_ITEMS=numbered(fixed[:MAX_MIS], "F"), BROKEN_ITEMS=numbered(broken[:MAX_MIS], "B"))
        base = cand
    return rules, {**log, "after": log["before"], "accepted": None}


########## calls ##########

class Calls:
    def __init__(self, cap):
        self.cap = cap

    def ask(self, tag):
        inner = debate.caller(self.cap, f"{TAG}/{tag}", [], tries=4)

        def ask(key, role, messages):
            with SLOTS:
                return inner(key, role, messages)
        return ask

    def labels(self, items, rules, tag):
        ask = self.ask(tag)

        def one(x):
            try:
                return hfc.parse_label(ask(PRIMARY, "label", [{"role": "user", "content": hfc.label_prompt(x, rules)}]), x)["label"]
            except llm.LLMError as e:
                print("  no label:", x["id"], str(e)[:120], flush=True)
                return None
        with ThreadPoolExecutor(24) as ex:
            return list(ex.map(one, items))

    def routed(self, items, rules, tag):
        """The three labelers with their grades: what the label + reason rule needs."""
        ask, keys = self.ask(tag), dict.fromkeys((PRIMARY, debate.DEBATER, debate.JUDGE))

        def one(x):
            first = {k: debate.label_and_grade(ask, k, "label", hfc.label_prompt(x, rules), x) for k in keys}
            return {"id": x["id"], "gold": x["gold"], "group": x["group"], "part": x.get("part"), "first": first, "judge": None}
        with ThreadPoolExecutor(24) as ex:
            return list(ex.map(one, items))

    def generate(self, tag):
        def generate(prompt, name):
            for n in range(2):
                with self.cap.hold(MAX_GEN_USD):
                    raw, _ = llm.chat([{"role": "user", "content": prompt}], {**GEN, **({"user": "retry"} if n else {})},
                                      f"{TAG}/gen/{tag}/{name}", retries=1)
                try:
                    obj = llm.parse_json(raw)
                    if isinstance(obj.get("edits"), list):
                        return obj
                except ValueError:
                    pass
            raise llm.LLMError("the generator gave no edits")
        return generate


def run_arm(arm, repeat, v0, parts, calls):
    """-> [{version, rules, review, update}] for v1..v5."""
    rules, seen, out = v0, list(parts["seed"]), []
    for n, part in enumerate(REPEATS[repeat], 1):
        tag, rng, items = f"{repeat}/{arm}/v{n}", random.Random(f"{repeat}|{arm}|{part}"), parts[part]
        if arm == "gate":
            rs = calls.routed(items, rules, tag)
            ids = choose_gate(rs, rng)
            wrong = {r["id"] for r in rs if debate._wrong(r)}
        else:
            ids, wrong = choose_random(items, rng), None
        seen += [x for x in items if x["id"] in set(ids)]
        rules, log = update(rules, seen, lambda ru, name: calls.labels(seen, ru, f"{tag}/{name}"), calls.generate(tag), seed=n)
        out.append({"version": n, "part": part, "rules": rules, "reviewed": sorted(ids), "update": log,
                    "ai_errors_in_review": None if wrong is None else len(wrong & set(ids))})
        print(f"[{repeat} {arm}] v{n}: {len(rules)} rules, seen items {log['before']:.3f} -> {log['after']:.3f} ({log['accepted']})", flush=True)
    return out


def run(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, parts = Calls(debate.Cap(cap_usd, before=before)), hfc.split(hfc.load())
    seed, hold = parts["seed"], parts["holdout"]
    v0, log0 = update([], seed, lambda ru, name: calls.labels(seed, ru, f"v0/{name}"), calls.generate("v0"), seed=0)
    print(f"v0: {len(v0)} rules, seed {log0['before']:.3f} -> {log0['after']:.3f}", flush=True)
    jobs = [(arm, rep) for rep in REPEATS for arm in ("gate", "random")]
    with ThreadPoolExecutor(len(jobs)) as ex:
        arms = dict(zip([f"{r}/{a}" for a, r in jobs], ex.map(lambda j: run_arm(j[0], j[1], v0, parts, calls), jobs)))
    data = {"v0": {"rules": v0, "update": log0}, "arms": arms, "cost_of_learning": calls.cap.used()}
    save(data)
    # only now the holdout: the label of every version, and the routing of the first and the last
    books = {"v0": v0, **{f"{k}/v{v['version']}": v["rules"] for k, vs in arms.items() for v in vs}}
    data["holdout"] = {"gold": [x["gold"] for x in hold], "group": [x["group"] for x in hold],
                       "labels": {k: calls.labels(hold, ru, f"holdout/{k}") for k, ru in books.items()}}
    save(data)
    data["routing"] = {k: calls.routed(hold, books[k], f"holdout/{k}") for k in ["v0", *(f"{a}/v5" for a in arms)]}
    save(data)
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


def save(data):
    (OUT / "grow.json").write_text(json.dumps(data, ensure_ascii=False))


########## report ##########

def differences(h, plus, minus):
    """Per item: mean correctness under the versions in `plus` minus the mean under `minus`."""
    ok = lambda k, i: h["labels"][k][i] == h["gold"][i]
    return [{"group": g, "d": sum(ok(k, i) for k in plus) / len(plus) - sum(ok(k, i) for k in minus) / len(minus)}
            for i, g in enumerate(h["group"])]


def show(name, h, plus, minus):
    ds = differences(h, plus, minus)
    lo, hi = debate.interval(ds, lambda r: r["d"])
    print(f"  {name:28} {sum(r['d'] for r in ds) / len(ds):+.1%}  ({lo:+.1%} to {hi:+.1%})")


def report():
    data = json.loads((OUT / "grow.json").read_text())
    h, n = data["holdout"], len(data["holdout"]["gold"])
    acc = {k: sum(a == g for a, g in zip(v, h["gold"])) / n for k, v in h["labels"].items()}
    print(f"holdout {n} items. v0 (frozen) {acc['v0']:.3f}, {len(data['v0']['rules'])} rules")
    for k, vs in data["arms"].items():
        print(f"  {k:9} " + "  ".join(f"v{v['version']} {acc[f'{k}/v{v_}']:.3f} ({len(v['rules'])}r{'' if v['update']['accepted'] else ' same'})"
                                      for v in vs for v_ in [v["version"]]), " AI errors in review", [v["ai_errors_in_review"] for v in vs])
    last = lambda arm, v=5: [f"{r}/{arm}/v{v}" for r in REPEATS]
    show("1 growth, gate v5 - v0", h, last("gate"), ["v0"])
    show("  random v5 - v0", h, last("random"), ["v0"])
    show("2 choice, gate - random at v5", h, last("gate"), last("random"))
    for r in REPEATS:
        show(f"  gate v5 - v0, repeat {r}", h, [f"{r}/gate/v5"], ["v0"])
    print("3 routing: kept / wrong at each threshold 6..10, and AUROC of agreement + grades")
    for k, rs in data["routing"].items():
        cells = [(x := debate.kept(rs, debate.COMPARED["reason"], t), f"{len(x)}/{sum(map(debate._wrong, x))}")[1] for t in range(6, 11)]
        best = debate.pick_threshold(rs, debate.COMPARED["reason"])
        x = debate.kept(rs, debate.COMPARED["reason"], best)
        print(f"  {k:12} {cells}  best with miss <= 1% (chosen on the same items): {len(x)} ({len(x) / n:.1%})")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
