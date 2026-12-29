"""Lineage, step 2: does the carried Playbook stay ahead once the new project gets expert labels? (12-29)

Step 1 (sb/lineage_start.py): with no label of a news release, the Playbook learned from health news stories by the same criteria scored
higher than no Playbook. Here both go on learning from the same releases:

  lineage  starts from the three story Playbooks of step 1
  empty    starts from nothing

Each of the three builds has its own releases, ROUND per round, two rounds; after a round the Playbook is revised once on all releases reviewed so
far (procedure of sb/cumulate.py). Both arms of a build see the same releases. Unlike the earlier accumulation, the generator may change, remove
and merge the carried rules (CARRIED). Measured on the 250 releases of step 1, whose results were known when this was written; the wording and the
decision below were fixed before any answer of step 2. The labeler never reads a label, reason, name or star rating of an expert.

Fixed before the run. Score as before: mean of the shares found of "Satisfactory" and "Not Satisfactory", mean of the three builds, releases
redrawn, 95% interval:
  ahead   lineage - empty, both after 20 releases     above 0 = the lineage stays ahead; below 0 = the carried rules are in the way;
                                                      otherwise no difference shown
  saved   lineage with no release - empty after 20    above 0 = the lineage is worth more than 20 reviewed releases; below 0 = less;
                                                      otherwise not told apart
Beside them, not part of the decision: after 10 releases, each build, what the releases add to each arm, and what became of the carried rules.
The interval covers the releases, not the spread between builds. The lineage has read the labels of 120 stories per build: what is compared is the
number of NEW labels. Some criteria need judgment, so the experts' label is not a fully objective answer.

  SB_BUDGET_USD=... ./run_debate_env.sh lineage speed-probe [--cap 6]     # paid, round 1 of one lineage build, learning releases only; the run reuses it
  SB_BUDGET_USD=... ./run_debate_env.sh lineage speed --cap 6             # paid; needs lineage_start.json; writes runs/projects/lineage_speed.json
  ./run_debate_env.sh lineage speed-report
"""
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import cumulate as M, debate, lineage as L, lineage_start as A, llm, screen
from .common import read_jsonl
from .projects import OUT

TAG = "projects/lineage_speed"
NAME, ROUND, ROUNDS = "releases", 10, 2
ARMS = ("lineage", "empty")
POINTS = tuple(ROUND * n for n in range(ROUNDS + 1))         # reviewed releases at which both arms are measured
CARRIED = ("\n\n(For you only: the parentheses before a rule name the projects it was learned in; do not write them yourself. Rules from \"reviewing "
           "health news stories\" come from the project before this one, where the same group of experts judged news stories by the same criteria. "
           "They are yours to change: revise a rule that does not fit news releases, remove a rule that causes errors, and merge rules that say the "
           "same thing by revising one and removing the other. Keep what holds here too.)")


########## data ##########

def split(path=L.SPLIT, sha=L.SPLIT_SHA):
    """-> (ids of the measured releases, [release ids of each build]). Fails when a release would serve two purposes."""
    measure, _ = A.split(path, sha)                          # keeps the measured ones apart from all others
    L.split(path, sha)                                       # keeps those of step 0 apart from all others
    s = json.loads(path.read_bytes())
    ids = [i for p in s["learn"] for i in p]
    if len(ids) != len(set(ids)) or set(ids) & (set(s["left_releases"]) | set(s["left_out_near_copies"])):
        raise ValueError("a release serves two purposes")
    return measure, s["learn"]


def chunks(ids):
    """The releases of a build in its rounds; the rest of the list stays unread."""
    return list(L.load({str(n): ids[n * ROUND:(n + 1) * ROUND] for n in range(ROUNDS)}).values())


def before():
    """Step 1: the story Playbooks and what they and no Playbook answered on the measured releases."""
    d = json.loads((OUT / "lineage_start.json").read_text())
    books = d["books"]["lineage"]
    if not all(books) or any(r["from"] != ["stories"] for b in books for r in b):
        raise ValueError("step 1 has no finished story Playbooks")
    return d["items"], books, d["labels"]["none"], A.measured(d, "lineage")


########## run ##########

class SpeedCalls(M.MainCalls):
    tag = TAG


def _calls(cap_usd):
    return SpeedCalls(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))


def grow(calls, arm, n, start, rounds, measure):
    project, tag = L.Reviews(), f"{arm}{n}"
    return M.learn(NAME, project, start, rounds, measure, lambda items, ru, t: calls.label(project, items, M.view(ru), f"{tag}/{t}"),
                   calls.generate(project, tag), 5000 + 100 * n, shared=CARRIED)


def probe(cap_usd):
    """Round 1 of lineage build 0 on its learning releases. Nothing is measured."""
    calls, books, learn = _calls(cap_usd), before()[1], split()[1]
    out = grow(calls, "lineage", 0, books[0], chunks(learn[0])[:1], lambda ru, t: None)
    r = out["log"][0]
    print(f"{r['n_seen']} labels, tried {[(t['step'], t['n_rules']) for t in r['tries']]}, learn {r['before']:.3f} -> {r['after']:.3f}, {r['accepted']}")
    print(f"carried rules {fate(books[0], out['rules'])}; spent ${calls.cap.used():.4f} of ${cap_usd}")


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    (items, books, none, carried), (measure, learn), calls, lock = before(), split(), _calls(cap_usd), threading.Lock()
    releases, test = L.Reviews(), L.load({"test": measure})["test"]
    if [x["id"] for x in test] != [x["id"] for x in items]:
        raise ValueError("other measured releases than in step 1")
    rounds = [chunks(ids) for ids in learn]
    result = {"balanced": True, "items": items, "labels": {"none": none}, "start": books, "arms": {a: [None] * len(learn) for a in ARMS}}

    def save(say):
        with lock:
            result["cost"] = calls.cap.used()
            (OUT / "lineage_speed.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
            print(f"{say}, spent ${result['cost']:.3f}", flush=True)

    def one(job):
        arm, n = job
        start, at_start = (books[n], carried[n]) if arm == "lineage" else ([], none)

        def measured(rules, t):
            if t == "round0":                                # answered in step 1
                return at_start
            return calls.label(releases, test, M.view(rules), f"test/{arm}{n}/{t}") if rules else none
        out = grow(calls, arm, n, start, rounds[n], measured)
        result["arms"][arm][n] = out
        save(f"[{arm}{n}] {[r['accepted'] for r in out['log']]}, {len(out['rules'])} rules, without a label {[c.count(None) for c in out['curve']]}")
    try:
        with ThreadPoolExecutor(len(ARMS) * len(learn)) as ex:
            list(ex.map(one, [(a, n) for n in range(len(learn)) for a in ARMS]))
    except (debate.CapReached, llm.BudgetExceeded) as e:
        print("stopped:", e)


########## report ##########

def fate(old, new):
    """What became of the carried rules."""
    now = {r["rid"]: r["text"] for r in new if "stories" in r["from"]}
    return {"kept": sum(now.get(r["rid"]) == r["text"] for r in old), "revised": sum(r["rid"] in now and now[r["rid"]] != r["text"] for r in old),
            "removed": sum(r["rid"] not in now for r in old), "new": sum("stories" not in r["from"] for r in new)}


def decide(ahead, saved):
    """The two intervals (low, high) -> what was fixed before the run."""
    side = lambda i, above, below, neither: above if i[0] > 0 else below if i[1] < 0 else neither
    return (side(ahead, "the lineage stays ahead", "the carried rules are in the way", "no difference shown"),
            side(saved, "worth more than 20 reviewed releases", "worth less than 20 reviewed releases", "not told apart from 20 reviewed releases"))


def report():
    d = json.loads((OUT / "lineage_speed.json").read_text())
    if not all(all(b) for b in d["arms"].values()):
        return print("the run is not finished: no decision")
    items, value = d["items"], lambda r: r["gain"]
    at = {(a, p): [b["curve"][k] for b in d["arms"][a]] for a in ARMS for k, p in enumerate(POINTS)}
    by = {k: A.rows(d, labels) for k, labels in at.items()}
    print(f"{len({x['group'] for x in items})} releases, {len(items)} labels {dict(Counter(x['gold'] for x in items))}")
    print("score after " + ", ".join(map(str, POINTS)) + " reviewed releases (builds)")
    for a in ARMS:
        print(f"  {a:8} " + "   ".join(f"{sum(r['with'] for r in by[a, p]) / len(items):.3f} ({' '.join(f'{screen.score(items, l, True):.3f}' for l in at[a, p])})" for p in POINTS))
        print("           found of Satisfactory / Not Satisfactory: " + "   ".join(" | ".join(" ".join(L.found(items, l, None, g) for g in L.LABELS) for l in at[a, p]) for p in POINTS))
    print("lineage minus empty, 95% interval")
    for p in POINTS:
        L.line(f"after {p}", A.minus(by["lineage", p], by["empty", p]), value)
        for n in range(len(d["start"])):
            L.line(f"  build {n}", A.minus(A.rows(d, [at["lineage", p][n]]), A.rows(d, [at["empty", p][n]])), value)
    print("lineage without a release minus empty")
    for p in POINTS[1:]:
        L.line(f"empty after {p}", A.minus(by["lineage", 0], by["empty", p]), value)
    print("what the releases add")
    for a in ARMS:
        for p in POINTS[1:]:
            L.line(f"{a}, {p} releases", A.minus(by[a, p], by[a, 0]), value)
    last = POINTS[-1]
    first, second = decide(*(debate.interval(A.minus(by["lineage", p], by["empty", last]), value) for p in (last, 0)))
    print(f"-> {first} after {last} releases; without one it is {second}")
    print(f"mean score per criterion after {last}: lineage, empty")
    for k in L.CRITERIA:
        own = lambda labels: screen.score(*zip(*[(x, l) for x, l in zip(items, labels) if x["criterion"] == k]), True)
        print(f"  {k:14}" + "  ".join(f"{sum(map(own, at[a, last])) / len(at[a, last]):.3f}" for a in ARMS))
    for a in ARMS:
        for n, b in enumerate(d["arms"][a]):
            print(f"-- {a}{n}: " + "; ".join(f"{r['n_seen']} labels {r['before']:.3f} -> {r['after']:.3f} {r['accepted']} ({r['n_rules']} rules)" for r in b["log"])
                  + (f"; carried rules {fate(d['start'][n], b['rules'])}" if a == "lineage" else ""))
            print("\n".join(f"  [{r['rid']} {'+'.join(r['from'])}] {r['text']}" for r in b["rules"]) or "  (no Playbook)")
    print(f"cost ${d['cost']:.4f}")


def main(step, cap_usd):
    {"speed-probe": lambda: probe(cap_usd), "speed": lambda: run(cap_usd), "speed-report": report}[step]()
