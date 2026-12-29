"""One Playbook per project against one Playbook carried from project to project (12-24).

Projects: HealthFC and FaithBench (does a text agree with its evidence) and TTCW (creative writing, a different kind of task).

  none         no Playbook
  per project  every project starts from an empty Playbook
  cumulative   a project starts from the Playbook of the projects before it and goes on updating it; all rules are in the prompt,
               each marked with the projects it was learned in
Orders: the three rotations, so that every project comes first, second and third once. The first project of an order is the
per-project run itself. Two repeats with other learning items (TTCW: the other half of the plots).

A project is learned in three rounds. After each round the experts have labeled another 60 items (TTCW: 6 stories, 84 judgments) and the
Playbook is revised once on all of them (sb/screen.py: edit -> relabel -> accept when the score rises, else one repair, else unchanged).
All conditions see the same items, drawn at random and not by the routing rule: only what the Playbook starts with differs.
The learning score counts the current project only; what happens to earlier projects is measured, not prevented.

Fixed before the run. d = cumulative minus per project on the same measured items, projects weighted equally, groups redrawn within a project:
  1  end        d after round 3, over the second and third projects of every order and both repeats (12 pairs).
                "Accumulation helps" = 95% interval above 0, "hurts" = below 0, otherwise "no difference shown"
  2  start      score with the Playbook of the earlier projects, before any review, minus no Playbook
  3  speed      d after round 1
  4  retention  score of an earlier project at the end of the order minus its score right after it was learned
  growth        per project: score after round 3 minus no Playbook
Score = accuracy; TTCW: mean of the shares found of "Yes" and "No". The interval covers the items, not the spread between builds, so
the 12 pairs are also listed one by one.
Measured items: HealthFC holdout (used once by the growth experiment, never to choose anything here), FaithBench passages that the screening
did not touch, TTCW the half that is not learned from.
  routing       HealthFC only, if at least $1.6 of the cap is left at the end: labels kept by the label + reason rule at miss <= 1%

  SB_BUDGET_USD=... ./run_debate_env.sh cumulate run [--cap 13]     # paid; runs/projects/cumulate.json
  ./run_debate_env.sh cumulate report

Follow-up (12-25): accumulation hurt. Is it the presence of the other projects' rules when labeling? `own` takes the 12 final carried
Playbooks, leaves out the rules that were not learned in the project at hand (wording, order and origin marks of the rest stay) and labels
the same measured items again. Nothing is learned. Fixed before the run, same pairs and intervals as `end`:
  recovered  own rules only minus all rules:    above 0 = the other rules cost score while labeling
  remaining  own rules only minus per project:  below 0 = the project's own rules came out worse too; 0 inside = no difference shown

  SB_BUDGET_USD=... ./run_debate_env.sh cumulate own --cap 0.8      # paid; runs/projects/cumulate_own.json
  ./run_debate_env.sh cumulate own-report
"""
import copy
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor

from . import debate, hfc, llm, projects, screen
from .common import PRIMARY, read_jsonl
from .projects import OUT, Calls

TAG = "projects/cumulate"
ORDERS = [("healthfc", "faithbench", "ttcw"), ("faithbench", "ttcw", "healthfc"), ("ttcw", "healthfc", "faithbench")]
REPEATS, ROUNDS, REVIEW, MEASURE = ("a", "b"), 3, 60, 250
ABOUT = {"healthfc": "checking health claims against evidence", "faithbench": "checking summaries against a passage", "ttcw": "judging short stories",
         "pubhealth": "rating health claims from a fact-checker's article", "stories": "reviewing health news stories", "releases": "reviewing health news releases"}
SHARED = ("\n\n(For you only: this skillbook is shared by several annotation projects. The parentheses before a rule name the projects it was learned "
          "in; do not write them yourself. Do not remove or narrow a rule of another project because it does not apply here. Revise it when one "
          "wording can serve both projects, and otherwise add rules for this project.)")
ROUTING_USD = 1.6


########## rules that remember where they come from ##########

def view(rules):
    """What labeler and generator read."""
    return [{**r, "text": f"({'; '.join(ABOUT[p] for p in r['from'])}) {r['text']}"} for r in rules]


def tagger(project):
    def tag(old, new):
        by = {r["rid"]: r for r in old}
        out = []
        for r in new:
            was = by.get(r["rid"])
            origin = list(was["from"]) if was else []
            if (was is None or was["text"] != r["text"]) and project not in origin:
                origin.append(project)
            out.append({**r, "from": origin})
        return out
    return tag


########## data ##########

def _set(p, wrong, right):
    p.max_wrong, p.max_right = wrong, right
    return p


def load():
    """-> {project: (Project, {repeat: (three chunks of learning items, measured items)})}"""
    h, parts = _set(projects.HealthFC(), 24, 16), hfc.split(hfc.load())
    pool = [x for p in ("seed", *debate.ROUNDS) for x in parts[p]]
    chunks = screen.take(pool, [REVIEW] * ROUNDS * 2)
    test = screen.take(parts["holdout"], (MEASURE,))[0]
    out = {"healthfc": (h, {r: (chunks[i * ROUNDS:(i + 1) * ROUNDS], test) for i, r in enumerate(REPEATS)})}
    f = _set(screen.FaithBench(), 24, 16)
    a, b, test = screen.take(f.load(), (screen.LEARN, screen.TEST, MEASURE))
    chunks = screen.take(a + b, [REVIEW] * ROUNDS * 2)
    out["faithbench"] = (f, {r: (chunks[i * ROUNDS:(i + 1) * ROUNDS], test) for i, r in enumerate(REPEATS)})
    t, reps = screen.TTCW(), {}
    for r, (learn, measured, _) in zip(REPEATS, t.builds()):
        plots = sorted({x["group"] for x in learn}, key=screen._order)
        n = len(plots) // ROUNDS
        reps[r] = ([[x for x in learn if x["group"] in plots[i * n:(i + 1) * n]] for i in range(ROUNDS)], measured)
    out["ttcw"] = (t, reps)
    return out


########## one project ##########

def learn(name, project, start, chunks, measure, label, generate, draw, shared=SHARED):
    """`shared` tells the generator how to treat rules of other projects.
    -> {"rules", "curve": labels of the measured items before any review and after each round, "log"}"""
    if any(name not in r["from"] for r in start):
        project = copy.copy(project)
        project.note = project.note + shared
    rules, seen, curve, log = start, [], [measure(start, "round0")], []
    for n, chunk in enumerate(chunks, 1):
        seen = seen + chunk
        one = screen.revise(project, rules, seen, lambda ru, step, n=n: label(seen, ru, f"round{n}/{step}"),
                            lambda prompt, step, n=n: generate(prompt, f"round{n}_{step}"), draw + n, tag=tagger(name), view=view)
        rules = one["rules"]
        log.append({"n_seen": len(seen), "accepted": one["accepted"], "before": one["before"], "after": one["after"], "n_rules": len(rules),
                    "tries": [{k: t[k] for k in ("step", "score", "n_rules")} for t in one["tries"]], "rules": rules})
        curve.append(measure(rules, f"round{n}"))
    return {"rules": rules, "curve": curve, "log": log}


class MainCalls(Calls):
    tag, slots = TAG, threading.BoundedSemaphore(48)


def run_repeat(rep, data, calls, save):
    def stage(name, start, tag):
        p, (chunks, test) = data[name][0], data[name][1][rep]
        out = learn(name, p, start, chunks, lambda ru, t: calls.label(p, test, view(ru), f"{tag}/{t}/measure"),
                    lambda items, ru, t: calls.label(p, items, view(ru), f"{tag}/{t}"), calls.generate(p, tag), 1000 * REPEATS.index(rep))
        print(f"[{tag}] {name}: {[l['accepted'] for l in out['log']]}, {len(out['rules'])} rules, spent ${calls.cap.used():.3f}", flush=True)
        return out

    with ThreadPoolExecutor(3) as ex:
        alone = dict(zip(data, ex.map(lambda n: stage(n, [], f"{rep}/alone"), data)))
        save(rep, {"alone": alone, "orders": {}})

        def follow(order):
            stages, tag = [{"project": order[0], **alone[order[0]], "earlier": {}}], f"{rep}/{order[0]}-first"
            for name in order[1:]:
                one = stage(name, stages[-1]["rules"], tag)
                earlier = {q["project"]: calls.label(data[q["project"]][0], data[q["project"]][1][rep][1], view(one["rules"]), f"{tag}/after-{name}/measure")
                           for q in stages}
                stages.append({"project": name, **one, "earlier": earlier})
            return stages
        orders = dict(zip(("-".join(o) for o in ORDERS), ex.map(follow, ORDERS)))
    save(rep, {"alone": alone, "orders": orders})


def routing(result, data, calls):
    """Three labelers with their grades on the measured HealthFC items."""
    ask, keys = debate.caller(calls.cap, f"{TAG}/routing", [], tries=4), dict.fromkeys((PRIMARY, debate.DEBATER, debate.JUDGE))
    test, last = data["healthfc"][1][REPEATS[0]][1], "-".join(ORDERS[1])
    books = {"none": []}
    for rep, r in result.items():
        books[f"{rep}/per project"] = r["alone"]["healthfc"]["rules"]
        books[f"{rep}/cumulative"] = r["orders"][last][-1]["rules"]
    out = {}
    for k, rules in books.items():
        def one(x, rules=rules):
            with calls.slots:
                first = {m: debate.label_and_grade(ask, m, "label", hfc.label_prompt(x, view(rules)), x) for m in keys}
            return {"id": x["id"], "gold": x["gold"], "group": x["group"], "first": first, "judge": None}
        with ThreadPoolExecutor(32) as ex:
            out[k] = list(ex.map(one, test))
    return out


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, data, lock = MainCalls(debate.Cap(cap_usd, before=before)), load(), threading.Lock()
    result = {"items": {n: {r: [{k: x[k] for k in ("id", "group", "gold")} for x in d[r][1]] for r in REPEATS} for n, (_, d) in data.items()}, "repeats": {}}

    def save(rep=None, value=None):
        with lock:
            if rep:
                result["repeats"][rep] = value
            result["cost"] = calls.cap.used()
            (OUT / "cumulate.json").write_text(json.dumps(result, ensure_ascii=False))
    spent = 0
    for rep in REPEATS:
        left = calls.cap.usd - calls.cap.used()
        if spent and left < 1.05 * spent + 0.6:                         # 0.6: what open calls reserve
            print(f"repeat {rep} not started: ${left:.2f} left, the first one cost ${spent:.2f}")
            break
        at = calls.cap.used()
        run_repeat(rep, data, calls, save)
        spent = calls.cap.used() - at
    if calls.cap.usd - calls.cap.used() >= ROUTING_USD:
        result["routing"] = routing(result["repeats"], data, calls)
        save()
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


########## follow-up: only the rules of the project at hand ##########

def own_rules(rules, project):
    return [r for r in rules if project in r["from"]]


class OwnCalls(MainCalls):
    tag = TAG + "-own"


def run_own(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(OwnCalls.tag + "/"))
    calls, data, result = OwnCalls(debate.Cap(cap_usd, before=before)), load(), json.loads((OUT / "cumulate.json").read_text())
    jobs = [(rep, order, st) for rep, r in result["repeats"].items() for order, stages in r["orders"].items() for st in stages[1:]]

    def one(job):
        rep, order, st = job
        project, test = data[st["project"]][0], data[st["project"]][1][rep][1]
        assert [x["id"] for x in test] == [x["id"] for x in result["items"][st["project"]][rep]]
        return calls.label(project, test, view(own_rules(st["rules"], st["project"])), f"{rep}/{order}")
    with ThreadPoolExecutor(3) as ex:
        labels = list(ex.map(one, jobs))
    out = {}
    for (rep, order, st), l in zip(jobs, labels):
        out.setdefault(rep, {}).setdefault(order, {})[st["project"]] = l
    (OUT / "cumulate_own.json").write_text(json.dumps({"labels": out, "cost": calls.cap.used()}, ensure_ascii=False))
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


def own_comparisons(result, labels):
    own = lambda rep, order, n, st, alone: labels[rep][order][st["project"]]
    return {"recovered": pairs(result, own, lambda *a: a[3]["curve"][-1]), "remaining": pairs(result, own, lambda *a: a[4]["curve"][-1])}


########## report ##########

def values(items, labels, balanced):
    """Per item: 1 or 0 for a right label, scaled so that the mean is the score."""
    return [w * len(items) * (p == x["gold"]) for w, x, p in zip(screen.weights(items, balanced), items, labels)]


def pairs(result, plus, minus):
    """plus / minus: function(repeat, order, stage number, stage, alone) -> labels. One entry per second and third project."""
    out = []
    for rep, r in result["repeats"].items():
        for order, stages in r["orders"].items():
            for n, st in enumerate(stages[1:], 1):
                name = st["project"]
                items, bal = result["items"][name][rep], name == "ttcw"
                a, b = (values(items, f(rep, order, n, st, r["alone"][name]), bal) for f in (plus, minus))
                out.append({"project": name, "repeat": rep, "order": order, "place": n + 1,
                            "rows": [{"group": x["group"], "id": x["id"], "d": p - q} for x, p, q in zip(items, a, b)],
                            "plus": sum(a) / len(a), "minus": sum(b) / len(b)})
    return out


def mean_of(ps):
    """Mean over the pairs of a project, then over projects."""
    by = {}
    for p in ps:
        by.setdefault(p["project"], []).append(p["plus"] - p["minus"])
    return sum(sum(v) / len(v) for v in by.values()) / len(by)


def interval(ps, n=2000, seed=0):
    """Groups redrawn within each project, the same draw for every pair that shares the items."""
    by = {}
    for p in ps:
        g = by.setdefault(p["project"], {})
        for r in p["rows"]:
            g.setdefault(r["group"], {}).setdefault(p["repeat"] + p["order"], []).append(r["d"])
    rng, draws = random.Random(seed), []
    for _ in range(n):
        total = 0
        for g in by.values():
            sums = {}
            for k in rng.choices(list(g), k=len(g)):
                for pair, ds in g[k].items():
                    s = sums.setdefault(pair, [0, 0])
                    s[0] += sum(ds)
                    s[1] += len(ds)
            total += sum(a / b for a, b in sums.values()) / len(sums)
        draws.append(total / len(by))
    draws.sort()
    return draws[int(.025 * n)], draws[int(.975 * n) - 1]


def verdict(lo, hi):
    return "accumulation helps" if lo > 0 else "accumulation hurts" if hi < 0 else "no difference shown"


def comparisons(result):
    none = lambda rep, order, n, st, alone: alone["curve"][0]
    return {"end": pairs(result, lambda *a: a[3]["curve"][-1], lambda *a: a[4]["curve"][-1]),
            "start": pairs(result, lambda *a: a[3]["curve"][0], none),
            "speed": pairs(result, lambda *a: a[3]["curve"][1], lambda *a: a[4]["curve"][1]),
            "growth": pairs(result, lambda *a: a[4]["curve"][-1], none)}


def retention(result):
    out = []
    for rep, r in result["repeats"].items():
        for order, stages in r["orders"].items():
            for st in stages[:-1]:
                name = st["project"]
                items = result["items"][name][rep]
                a, b = (values(items, l, name == "ttcw") for l in (stages[-1]["earlier"][name], st["curve"][-1]))
                out.append({"project": name, "repeat": rep, "order": order, "rows": [{"group": x["group"], "id": x["id"], "d": p - q} for x, p, q in zip(items, a, b)],
                            "plus": sum(a) / len(a), "minus": sum(b) / len(b)})
    return out


def show(comp):
    for name, ps in comp.items():
        lo, hi = interval(ps)
        print(f"{name:10} {mean_of(ps):+.1%} ({lo:+.1%} to {hi:+.1%})" + (f"  -> {verdict(lo, hi)}" if name == "end" else ""))
        for p in dict.fromkeys(q["project"] for q in ps):
            own = [q for q in ps if q["project"] == p]
            lo, hi = interval(own)
            print(f"    {p:10} {mean_of(own):+.1%} ({lo:+.1%} to {hi:+.1%})  " + "  ".join(f"{q['minus']:.3f}->{q['plus']:.3f}" for q in own))


def own_report():
    result, own = json.loads((OUT / "cumulate.json").read_text()), json.loads((OUT / "cumulate_own.json").read_text())
    show(own_comparisons(result, own["labels"]))
    for rep, orders in own["labels"].items():
        for order, by in orders.items():
            for name, l in by.items():
                rules = next(s["rules"] for s in result["repeats"][rep]["orders"][order] if s["project"] == name)
                print(f"  {rep} {order:28} {name:10} {len(own_rules(rules, name))} of {len(rules)} rules, {l.count(None)} of {len(l)} without a label")
    print(f"cost ${own['cost']:.4f}")


def report():
    result = json.loads((OUT / "cumulate.json").read_text())
    show({**comparisons(result), "retention": retention(result)})
    print("curves: before any review, after rounds 1, 2, 3")
    for rep, r in result["repeats"].items():
        for key, runs in [("per project", [{"project": k, **v} for k, v in r["alone"].items()]), *((o, s[1:]) for o, s in r["orders"].items())]:
            for st in runs:
                items = result["items"][st["project"]][rep]
                print(f"  {rep} {key:28} {st['project']:10}", [round(sum(values(items, l, st["project"] == "ttcw")) / len(items), 3) for l in st["curve"]],
                      [l["accepted"] for l in st["log"]], f"{len(st['rules'])} rules")
    for k, rs in result.get("routing", {}).items():
        keep = debate.COMPARED["reason"]
        cells = [(x := debate.kept(rs, keep, t), f"{len(x)}/{sum(map(debate._wrong, x))}")[1] for t in range(6, 11)]
        x = debate.kept(rs, keep, debate.pick_threshold(rs, keep))
        print(f"routing {k:16} kept / wrong at t=6..10 {cells}; best with miss <= 1% (chosen on the same items) {len(x)} of {len(rs)}")
    print(f"cost ${result['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report, "own": lambda: run_own(cap_usd), "own-report": own_report}[step]()
