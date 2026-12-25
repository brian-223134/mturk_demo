"""Does a task need fewer expert labels when it starts with the Playbooks of the lab's other tasks? (12-25)

The three grounding tasks of dataset A share questions and documents and all ask for a yes/no judgment:
  a1 do the pre-selected facts cover a subquery, a2 is a fact grounded in a chunk, a3 does a chunk cover a subquery.
Conditions for each task, before any of its own labels are used:
  none       no Playbook
  inherited  the rules of the two other tasks, each marked with the task it was learned in
  own        the task's own Playbook. Reference only: it was learned from expert labels of this very task
Nothing is learned here. The Playbooks come from the train questions, everything is measured on the test questions.

Labels and grades: two labelers (primary + judge) label, then grade every label 1-10, as in the rule the lab reports (both agree, both at 10).
The grading text leaves out the weak-spot notes in every condition, because those were learned from the task's own expert labels.
Items: a1 all test units; a2 and a3 one target model per question (its answers rotate); a2 CHUNKS chunks per question drawn once.

Measure: expert labels needed = share of all judgments that must go to experts so that the wrong labels the AI keeps stay at 1% of all
judgments. Judgments are kept in the order of the lower of the two grades, then the higher one; the level that crosses 1% is kept in part.
Without agreement or without a grade a judgment always goes to an expert.

Fixed before the run (questions redrawn, the same draw for every task and condition, the three tasks weighted equally):
  inherited minus none   95% interval below 0 = "fewer expert labels", then the three-task growth experiment is worth its cost;
                         above 0 = "more expert labels"; otherwise "no difference shown", and the claim about growth is limited to one project
  own minus none         read first: if this is not below 0 either, the tasks have no room to show an effect and the comparison above
                         says little about carrying rules
Beside it, not used for the verdict: both at 10, one common threshold for the three tasks, accuracy of the primary label.

  SB_BUDGET_USD=... ./run_debate_env.sh inherit run [--cap 5]     # paid; writes runs/projects/inherit.json
  ./run_debate_env.sh inherit report
"""
import json
import random
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import confx, debate, llm, multi10, render
from . import labels as L
from .common import GROUND_TASKS, PRIMARY, T, read_jsonl, units
from .debate import JUDGE
from .projects import OUT

TAG = "projects/inherit"
CONDS = ("none", "inherited", "own")
KEYS = (PRIMARY, JUDGE)
ALIAS = {T[a]: a for a in ("a1", "a2", "a3")}
ABOUT = {"a1": "judging whether a set of facts covers a subquery", "a2": "judging whether a fact is grounded in a chunk",
         "a3": "judging whether a chunk covers a subquery"}
ORDER = ("a1", "a3", "a2")                                   # cheapest first
CHUNKS = 6
TARGET = 0.01
NO_NOTES = multi10.RUBRIC10 + "\n\nKnown weak spots for this task: none recorded yet."


########## what is labeled, with which rules ##########

def rules_for(task, cond):
    """None = the prompt has no guide section."""
    if cond == "none":
        return None
    if cond == "own":
        return confx.rules_for(task, True)
    return [f"(learned in another task: {ABOUT[ALIAS[t]]}) {r}" for t in GROUND_TASKS if t != task for r in confx.rules_for(t, True)]


def pick(task, us):
    """One target model per question for the tasks whose judgments repeat or are plenty. Fixed by the question's place in the sorted list."""
    if task == T["a1"]:
        return list(us)
    by = defaultdict(list)
    for u in us:
        by[u["qid"]].append(u)
    return [sorted(by[q], key=lambda u: u["target_model"])[i % len(by[q])] for i, q in enumerate(sorted(by))]


def chunk_sample(task, unit, calls):
    if task != T["a2"] or len(calls) <= CHUNKS:
        return calls
    keep = set(random.Random(f"inherit/{unit['qid']}").sample(range(len(calls)), CHUNKS))
    return [c for i, c in enumerate(calls) if i in keep]


def load(task):
    """[(call, unit with the expert labels)]"""
    from .confan import gold_units
    gold = {u["id"]: u for u in gold_units(task, "test")}
    return [(c, gold[u["id"]]) for u in pick(task, units(task, "test")) for c in chunk_sample(task, u, render.calls(task, u))]


########## calls ##########

def judge_call(ask, call, unit, rules):
    """-> one row per judgment: gold, the labels of the two labelers, their grades (None = missing)"""
    first = [{"role": "user", "content": confx.prompt(call, rules, None)}]
    golds = [g for g, _ in L.decisions(call, unit, None)]
    preds, grades = [], []
    for key in KEYS:
        p, g = [None] * len(golds), [None] * len(golds)
        try:
            raw = ask(key, "label", first)
            pred, _ = L.parse(call, unit, raw)
            if pred is not None:
                p = [x for _, x in L.decisions(call, unit, pred)]
                g = multi10.grades(call, unit, ask(key, "grade", first + [
                    {"role": "assistant", "content": raw}, {"role": "user", "content": multi10.turn2(call, unit, pred, NO_NOTES)}]))
        except llm.LLMError as e:
            print("  missing:", call.call_id, str(e)[:120], flush=True)
        preds.append(p)
        grades.append(g)
    return [{"q": unit["qid"], "gold": gold, "preds": [p[i] for p in preds], "grades": [g[i] for g in grades]} for i, gold in enumerate(golds)]


def collect(cap, task, cond, todo):
    ask, rules = debate.caller(cap, f"{TAG}/{ALIAS[task]}/{cond}", [], tries=4), rules_for(task, cond)
    with ThreadPoolExecutor(48) as ex:
        return [r for rows in ex.map(lambda cu: judge_call(ask, *cu, rules), todo) for r in rows]


def run(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    cap, result = debate.Cap(cap_usd, before=before), {"rows": {}}
    todo = {a: load(T[a]) for a in ORDER}
    print({a: len(x) for a, x in todo.items()}, "calls per labeler and turn")
    for cond, a in [(c, a) for a in ORDER for c in ("none", "inherited")] + [("own", a) for a in ORDER]:
        try:
            rows = collect(cap, T[a], cond, todo[a])
        except debate.CapReached as e:
            print(f"stopped before {cond} {a} was complete: {e}")
            break
        result["rows"].setdefault(cond, {})[a] = rows
        result["cost"] = cap.used()
        (OUT / "inherit.json").write_text(json.dumps(result))
        print(f"[{cond} {a}] {len(rows)} judgments, {sum(None in r['preds'] for r in rows)} without a label, "
              f"{sum(None not in r['preds'] and None in r['grades'] for r in rows)} without a grade, spent ${cap.used():.3f}", flush=True)
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


########## expert labels needed (no API calls) ##########

def level(row):
    """Place in the order in which the AI keeps judgments; None = always to an expert."""
    if None in row["preds"] or None in row["grades"] or row["preds"][0] != row["preds"][1]:
        return None
    return min(row["grades"]), max(row["grades"])


def by_question(rows):
    """{question: [judgments, {level: [judgments, wrong]}]}"""
    out = {}
    for r in rows:
        q = out.setdefault(r["q"], [0, {}])
        q[0] += 1
        if (lv := level(r)) is not None:
            c = q[1].setdefault(lv, [0, 0])
            c[0] += 1
            c[1] += r["preds"][0] != r["gold"]
    return out


def pooled(questions, weight=None):
    """-> (judgments, {level: [judgments, wrong]}). weight: {question: times drawn}"""
    total, hist = 0, {}
    for q, (n, levels) in questions.items():
        w = 1 if weight is None else weight.get(q, 0)
        if w:
            total += w * n
            for lv, (k, bad) in levels.items():
                h = hist.setdefault(lv, [0, 0])
                h[0] += w * k
                h[1] += w * bad
    return total, hist


def needed(questions, weight=None, target=TARGET):
    """Share of all judgments that must go to experts for a miss of at most `target`."""
    total, hist = pooled(questions, weight)
    kept, room = 0, target * total
    for lv in sorted(hist, reverse=True):
        k, bad = hist[lv]
        if bad > room:
            kept += k * room / bad
            break
        kept, room = kept + k, room - bad
    return 1 - kept / total


def both_at_10(questions, weight=None):
    """Share that goes to experts under the rule the lab reports, whatever its miss is."""
    total, hist = pooled(questions, weight)
    return 1 - hist.get((10, 10), [0])[0] / total


def compare(rows, plus, minus, tasks=ORDER, n=2000, seed=0, measure=needed):
    """Difference in the expert share, tasks weighted equally -> (difference, low, high)"""
    side = {(c, a): by_question(rows[c][a]) for c in (plus, minus) for a in tasks}
    diff = lambda w: sum(measure(side[plus, a], w) - measure(side[minus, a], w) for a in tasks) / len(tasks)
    qs, rng, draws = sorted({q for s in side.values() for q in s}), random.Random(seed), []
    for _ in range(n):
        w = defaultdict(int)
        for q in rng.choices(qs, k=len(qs)):
            w[q] += 1
        draws.append(diff(w))
    draws.sort()
    return diff(None), draws[int(.025 * n)], draws[int(.975 * n) - 1]


def verdict(lo, hi):
    return "fewer expert labels" if hi < 0 else "more expert labels" if lo > 0 else "no difference shown"


def at_least(rows, t):
    """The AI keeps what both labelers agree on with grades of t or more -> (kept, wrong among them), as shares of all judgments"""
    kept = [r for r in rows if (level(r) or (0,))[0] >= t]
    return len(kept) / len(rows), sum(r["preds"][0] != r["gold"] for r in kept) / len(rows)


def common_threshold(by_task):
    """Lowest grade whose miss is below the target in every task."""
    return next((t for t in range(1, 11) if all(at_least(rows, t)[1] < TARGET for rows in by_task.values())), None)


def report():
    result = json.loads((OUT / "inherit.json").read_text())
    rows = result["rows"]
    done = [c for c in CONDS if len(rows.get(c, {})) == len(ORDER)]
    print("expert labels needed for a miss of 1%")
    for a in sorted(ORDER):
        print(f"  {a} {len(rows['none'][a])} judgments  " + "  ".join(f"{c} {needed(by_question(rows[c][a])):.1%}" for c in CONDS if a in rows.get(c, {})))
    for plus, minus in (("own", "none"), ("inherited", "none"), ("inherited", "own")):
        if plus in done and minus in done:
            d, lo, hi = compare(rows, plus, minus)
            print(f"{plus} - {minus}: {d:+.1%} ({lo:+.1%} to {hi:+.1%})  -> {verdict(lo, hi)}")
            for a in sorted(ORDER):
                d, lo, hi = compare(rows, plus, minus, (a,))
                print(f"    {a} {d:+.1%} ({lo:+.1%} to {hi:+.1%})")
            d, lo, hi = compare(rows, plus, minus, measure=both_at_10)
            print(f"    expert share under both at 10: {d:+.1%} ({lo:+.1%} to {hi:+.1%})")
    for c in done:
        t = common_threshold(rows[c])
        print(f"-- {c}: common threshold {t}")
        for a in sorted(ORDER):
            rs = rows[c][a]
            both, com = at_least(rs, 10), at_least(rs, t) if t else (0, 0)
            pairs = [(r["gold"], bool(r["preds"][0])) for r in rs]
            print(f"    {a} both at 10: keeps {both[0]:.1%}, miss {both[1]:.2%} | common: keeps {com[0]:.1%}, miss {com[1]:.2%} | "
                  f"accuracy {sum(r['preds'][0] == r['gold'] for r in rs) / len(rs):.1%}, F1 {L.metric(T[a], pairs):.3f}, "
                  f"labelers agree {sum(r['preds'][0] == r['preds'][1] for r in rs) / len(rs):.1%}, "
                  f"wrong at 9 or 10: {round(at_least(rs, 9)[1] * len(rs))}")
    print(f"cost ${result['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
