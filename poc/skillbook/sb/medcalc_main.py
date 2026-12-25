"""Main experiment on clinical calculations: does expert knowledge build up, do edge cases help when they come back, is there more than the book? (12-25)

The pilot (sb/medcalc.py) showed that a Playbook of general principles, knowledge about single calculators and edge cases lifts the agent from
62.5% to 74.4%. It left two questions open, because hardly any evaluation item met the condition of a learned edge case, and because the gain
over the published calculator came from notes with a unit typo. This run asks both, on items that no experiment has used.

Learning: two Playbooks (builds a and b), each from ROUNDS rounds of 40 items (two per calculator, one of them an edge item where there is one),
same generator prompt and same rule for dropping a round as in the pilot. Items with a unit typo are never learned from. No learning item was
used in the pilot, and none shares its patient note with the test items.
Measured on
  test    the 20 items per calculator of the test file, 400 in all, never used before
  back    items of the train file, not used otherwise, whose expert working has a rare step that a learned edge item of the same build also has:
          the exception comes back with another patient. At most BACK per calculator, chosen before any answer. It differs per build
Conditions: none | spec (published code of the calculator) | book (the Playbook) | no_edge (the same Playbook without its edge entries) |
            spec_book (both)

Fixed before the run (mean of the two builds, calculators redrawn, 95% interval; above 0 = yes, below 0 = it hurts, otherwise not shown):
  1. book - none, test          knowledge builds up
  2. book - no_edge, back       keeping edge cases helps when the exception comes back
  3. spec_book - spec, test     the agent learns more from experts than the published calculator tells it (candidate for tacit knowledge)
Each question is answered on its own. For calculators without an edge entry the two prompts of question 2 are the same, so they count as 0.
Beside them: scores and equations, edge items of the test file (rare by the counts of the train file), each build alone. If the cap allows:
no_edge on test, the Playbook after rounds 1 and 3, general principles alone, rounds 2 and 4.

  SB_BUDGET_USD=... ./run_debate_env.sh medcalc main [--cap 4.5]            # paid; writes runs/projects/medcalc_main.json
  ./run_debate_env.sh medcalc main-report
"""
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import cumulate as M, debate, llm, medcalc as K
from .common import read_jsonl
from .projects import OUT

TAG = "projects/medcalc_main"
BUILDS = ("a", "b")
ROUNDS, BACK = 5, 30
QUESTIONS = (("knowledge builds up", "test", "book", "none"), ("edge cases help when they come back", "back", "book", "no_edge"),
             ("more than the published calculator", "test", "spec_book", "spec"))


########## items ##########

def rare_steps(items):
    """-> function: the steps of an item that fewer than RARE of these items have"""
    seen = Counter(s for x in items for s in K.steps_of(x["solution"]))
    return lambda x: {s for s in K.steps_of(x["solution"]) if seen[s] / len(items) < K.RARE}


def choose(train, test, learned, avoid, seed=1):
    """-> {"test": [items], "rounds": {build: [[items]]}, "back": {build: [items]}}"""
    rng, out = random.Random(seed), {"test": [], "rounds": {b: [[] for _ in range(ROUNDS)] for b in BUILDS}, "back": {b: [] for b in BUILDS}}
    rare = {c: rare_steps(train[c]) for c in learned}
    for c in learned:
        out["test"] += [{**x, "edge": bool(rare[c](x))} for x in test[c]]
    used = set(avoid) | {x["group"] for x in out["test"]}

    def take(pool, n, used):
        got = []
        for x in pool:
            if len(got) < n and x["group"] not in used:
                used.add(x["group"])
                got.append(x)
        return got
    pools = {c: [x for x in rng.sample(train[c], len(train[c])) if not x["typo"]] for c in learned}
    for c in learned:
        for r in range(ROUNDS):
            for b in BUILDS:
                one = take([x for x in pools[c] if x["edge"]], 1, used)
                out["rounds"][b][r] += one + take([x for x in pools[c] if not x["edge"]], 2 - len(one), used)
    for b in BUILDS:
        for c in learned:
            met = set().union(*(rare[c](x) for r in out["rounds"][b] for x in r if x["calc"] == c))
            out["back"][b] += take([x for x in pools[c] if rare[c](x) & met], BACK, set(used))
    return out


def prepare():
    train, test = K.load(), K.load(K.DATA / "test.csv")
    specs = {c: K.spec(c) for c in train}
    pilot = K.split(train, specs)
    avoid = {x["group"] for r in pilot["rounds"] for x in r} | {x["group"] for x in pilot["eval"]}
    return {"learned": pilot["learned"], **choose(train, test, pilot["learned"], avoid)}, specs


########## run ##########

def without_edge(book):
    return [e for e in book if e["kind"] != "edge"]


def run(cap_usd):
    data, specs = prepare()
    agent = K.Agent(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))), specs, TAG)
    meta = lambda xs: [{k: x[k] for k in ("id", "calc", "score", "edge", "gold", "low", "high")} for x in xs]
    result = {"learned": data["learned"], "test": meta(data["test"]), "back": {b: meta(data["back"][b]) for b in BUILDS}, "learn": {}, "answers": {}}

    def save():
        result["cost"] = agent.cap.used()
        (OUT / "medcalc_main.json").write_text(json.dumps(result, ensure_ascii=False))

    def measure(where, name, book=(), with_spec=False, build=""):
        items = data["test"] if where == "test" else data["back"][build]
        key = "/".join(p for p in (where, name, build) if p)
        got = agent.answer(items, "cases", book, key, with_spec=with_spec)
        result["answers"][key] = got
        print(f"[{key}] {sum(K.right(x, a['answer']) for x, a in zip(items, got))} right of {len(items)}, spent ${agent.cap.used():.3f}", flush=True)
        save()

    def build(b):
        return K.learn("cases", data["rounds"][b], lambda items, f, book, n: agent.answer(items, f, book, f"learn/{b}/{n}"),
                       lambda text, name: agent.generate(text, f"main_{b}/{name}"), say=lambda s: print(f"{b} {s}", flush=True))
    try:
        measure("test", "none")
        measure("test", "spec", with_spec=True)
        with ThreadPoolExecutor(len(BUILDS)) as ex:
            result["learn"] = dict(zip(BUILDS, ex.map(build, BUILDS)))
        save()
        books = {b: [r["book"] for r in result["learn"][b]] for b in BUILDS}
        for name, where, book, with_spec in (("book", "test", lambda b: books[b][-1], False), ("spec_book", "test", lambda b: books[b][-1], True),
                                             ("none", "back", lambda b: (), False), ("book", "back", lambda b: books[b][-1], False),
                                             ("no_edge", "back", lambda b: without_edge(books[b][-1]), False),
                                             ("no_edge", "test", lambda b: without_edge(books[b][-1]), False),
                                             ("round1", "test", lambda b: books[b][0], False), ("round3", "test", lambda b: books[b][2], False),
                                             ("general", "test", lambda b: [e for e in books[b][-1] if e["kind"] == "general"], False),
                                             ("round2", "test", lambda b: books[b][1], False), ("round4", "test", lambda b: books[b][3], False)):
            for b in BUILDS:
                measure(where, name, book(b), with_spec, b)
    except debate.CapReached as e:
        print("stopped:", e)
    save()
    print(f"cost ${agent.cap.used():.4f} of ${cap_usd}")


########## report ##########

def answers(result, where, name, b):
    got = result["answers"]
    return got.get(f"{where}/{name}/{b}", got.get(f"{where}/{name}"))


def items(result, where, b):
    return result["test"] if where == "test" else result["back"][b]


def score(result, where, name, pick, builds=BUILDS):
    """Mean over the builds; None where a build was not measured."""
    vals = []
    for b in builds:
        got = answers(result, where, name, b)
        rows = [K.right(x, a["answer"]) for x, a in zip(items(result, where, b), got) if pick(x, b)] if got else []
        if not rows:
            return None
        vals.append(sum(rows) / len(rows))
    return sum(vals) / len(vals)


def diff(result, where, plus, minus, pick, builds=BUILDS):
    """-> (difference, low, high): mean of the builds, calculators redrawn"""
    pairs = []
    for b in builds:
        rows = [{"group": x["calc"], "d": K.right(x, p["answer"]) - K.right(x, m["answer"])}
                for x, p, m in zip(items(result, where, b), answers(result, where, plus, b), answers(result, where, minus, b)) if pick(x, b)]
        pairs.append({"project": "", "repeat": b, "order": "", "rows": rows})
    return sum(sum(r["d"] for r in p["rows"]) / len(p["rows"]) for p in pairs) / len(pairs), *M.interval(pairs)


def verdict(lo, hi):
    return "yes" if lo > 0 else "it hurts" if hi < 0 else "not shown"


def report():
    result = json.loads((OUT / "medcalc_main.json").read_text())
    last = {b: log[-1]["book"] for b, log in result["learn"].items()}
    own = {b: {e["calculator"] for e in book if e["kind"] == "edge"} for b, book in last.items()}
    known = {b: {e["calculator"] for e in book if e["calculator"]} for b, book in last.items()}
    picks = {"all": lambda x, b: True, "scores": lambda x, b: x["score"], "equations": lambda x, b: not x["score"], "edge items": lambda x, b: x["edge"],
             "has own entry": lambda x, b: x["calc"] in known[b], "no own entry": lambda x, b: x["calc"] not in known[b],
             "has edge entry": lambda x, b: x["calc"] in own[b]}
    for where in ("test", "back"):
        names = list(dict.fromkeys(k.split("/")[1] for k in result["answers"] if k.startswith(where + "/")))
        print(f"{where} ({' and '.join(str(len(items(result, where, b))) for b in BUILDS)} items)   " + "  ".join(names))
        for k, p in picks.items():
            vals = [score(result, where, n, p) for n in names]
            print(f"  {k:16}" + "  ".join("  -  " if v is None else f"{v:.1%}" for v in vals))
        for b in BUILDS:
            vals = [score(result, where, n, picks["all"], (b,)) for n in names]
            print(f"  build {b:10}" + "  ".join("  -  " if v is None else f"{v:.1%}" for v in vals))
    for title, where, plus, minus in QUESTIONS:
        if None in (score(result, where, plus, picks["all"]), score(result, where, minus, picks["all"])):
            continue
        d, lo, hi = diff(result, where, plus, minus, picks["all"])
        print(f"== {title}: {plus} - {minus} on {where} {d:+.1%} ({lo:+.1%} to {hi:+.1%}) -> {verdict(lo, hi)}")
    print("beside them")
    for where, plus, minus in (("test", "book", "none"), ("test", "spec", "none"), ("test", "book", "spec"), ("test", "spec_book", "spec"), ("test", "book", "no_edge"),
                               ("test", "book", "round1"), ("test", "general", "none"), ("back", "book", "none"), ("back", "book", "no_edge")):
        for k, p in picks.items():
            if None not in (score(result, where, plus, p), score(result, where, minus, p)):
                d, lo, hi = diff(result, where, plus, minus, p)
                print(f"  {where} {plus} - {minus}, {k:16} {d:+.1%} ({lo:+.1%} to {hi:+.1%})")
    for b, log in result["learn"].items():
        print(f"-- build {b}: " + ", ".join(f"round {r['round']} {r['right_before']}->{r['right_after']}/{r['n']} {'kept' if r['kept'] else 'dropped'}" for r in log)
              + f"; {dict(Counter(e['kind'] for e in last[b]))}")
        print(K.show_cases(last[b]))
    print(f"cost ${result['cost']:.4f}")
