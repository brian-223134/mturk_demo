"""Lineage, step 1: does a Playbook from the project before help before the new project has any expert label? (12-29)

Step 0 (sb/lineage.py) showed room for a Playbook on news releases. Here nothing is learned from releases. The project before is what changes:

  none     no Playbook
  lineage  health news stories, the same four criteria, judged by the same group of reviewers       three builds
  experts  the same stories and reviewers, four other criteria (costs, conflicts, availability, novelty)       three builds
  domain   HealthFC, health claims judged by other experts with other labels       final per-project Playbooks of sb/cumulate.py, repeats a and b
  far      TTCW, short stories       the same

A build learns from 120 stories, 40 per round for three rounds, with the procedure of sb/cumulate.py (the generator reads SHOWN of the reviewed
stories). Builds share no story, and lineage and experts learn from the same ones. As in sb/cumulate.py the labeler reads every rule with a mark
of the project it was learned in, in all conditions. The labeler never reads a label, reason, name or star rating of an expert.
Measured on 250 releases that no earlier step opened: runs/lineage_design/split.json, checked by its hash.

Fixed before the run. Score as in step 0: mean of the shares found of "Satisfactory" and "Not Satisfactory", mean of the builds of a condition,
releases redrawn, 95% interval:
  lineage - none     above 0 = the lineage helps; below 0 = it hurts and the comparison stops; otherwise not shown
  lineage - domain   above 0 = better than what a near domain gives
Beside them, not part of the decision: every other condition minus none, each build and each criterion. The interval covers the releases, not the
spread between builds, so the builds are listed. Some criteria need judgment, so the experts' label is not a fully objective answer.

  SB_BUDGET_USD=... ./run_debate_env.sh lineage start-probe [--cap 8]     # paid, 10 requests on learning stories; the run reuses the answers
  SB_BUDGET_USD=... ./run_debate_env.sh lineage start --cap 8             # paid; writes runs/projects/lineage_start.json
  ./run_debate_env.sh lineage start-report
"""
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import cumulate as M, debate, lineage as L, llm, screen
from .common import PRIMARY, read_jsonl
from .projects import OUT

TAG = "projects/lineage_start"
ROUND, SHOWN, PROBE = 40, 20, 5
SAME = {"benefits": (1, "Does the story adequately quantify the benefits of the treatment/test/product/procedure?"),
        "harms": (2, "Does the story adequately explain/quantify the harms of the intervention?"),
        "evidence": (3, "Does the story seem to grasp the quality of the evidence?"),
        "alternatives": (6, "Does the story compare the new approach with existing alternatives?")}
OTHER = {"costs": (0, "Does the story adequately discuss the costs of the intervention?"),
         "conflicts": (5, "Does the story use independent sources and identify conflicts of interest?"),
         "availability": (7, "Does the story establish the availability of the treatment/test/product/procedure?"),
         "novelty": (8, "Does the story establish the true novelty of the approach?")}
LEARNED, OLD = {"lineage": SAME, "experts": OTHER}, {"domain": "healthfc", "far": "ttcw"}
ORDER = ("lineage", "domain", "experts", "far")              # measured in this order, so a cap cuts the least important first


########## data ##########

def split(path=L.SPLIT, sha=L.SPLIT_SHA):
    """-> (ids of the measured releases, [story ids of each build]). Fails when a text would serve two purposes."""
    early = {i for p in L.split(path, sha).values() for i in p}
    s = json.loads(path.read_bytes())
    stories = [i for p in s["story_learn"] for i in p]
    later = {i for p in s["learn"] for i in p} | set(s["left_releases"]) | set(s["left_out_near_copies"])
    near = {i for v in s["left_out_near_copies"].values() for i in v}
    if (len(set(s["measure"])) != len(s["measure"]) or set(s["measure"]) & (early | later) or len(set(stories)) != len(stories)
            or set(stories) & (near | early | set(s["measure"]))):
        raise ValueError("a text serves two purposes")
    if [[at for at, _ in c.values()] for c in (SAME, OTHER)] != [s["same_criteria"], s["other_criteria"]]:
        raise ValueError("other criteria than in the fixed list")
    return s["measure"], s["story_learn"]


class Stories(L.Reviews):
    def __init__(self, condition):
        super().__init__(f"stories-{condition}", "news story", LEARNED[condition])

    def shown_from(self, items, preds, draw):
        """The generator reads whole stories, so it gets the items of SHOWN stories only."""
        ids = set(sorted({x["group"] for x in items}, key=lambda s: screen._order(f"{draw}|{s}"))[:SHOWN])
        keep = [i for i, x in enumerate(items) if x["group"] in ids]
        return [items[i] for i in keep], [preds[i] for i in keep]


def chunks(ids, condition):
    """The stories of a build in its rounds."""
    rounds = {str(n): ids[n * ROUND:(n + 1) * ROUND] for n in range(len(ids) // ROUND)}
    return list(L.load(rounds, kind="HealthStory", criteria=LEARNED[condition]).values())


########## run ##########

class StartCalls(M.MainCalls):
    tag = TAG


def _calls(cap_usd):
    return StartCalls(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))


def probe(cap_usd):
    calls, stories, log, none, labels = _calls(cap_usd), split()[1], [], 0, 0
    ask = debate.caller(calls.cap, f"{TAG}/probe", log)
    for condition in LEARNED:
        for n, (prompt, ids, parse) in enumerate(Stories(condition).requests(chunks(stories[0], condition)[0], [])[:PROBE]):
            raw = ask(PRIMARY, "label", [{"role": "user", "content": prompt}])
            none, labels = none + parse(raw).count(None), labels + len(ids)
            if not n:
                print(raw)
    mean = lambda k: sum(c[k] or 0 for c in log) / len(log)
    print(f"{len(log)} requests, {labels} labels, {none} without a label; mean tokens in {mean('prompt_tokens'):.0f} out {mean('completion_tokens'):.0f} "
          f"reasoning {mean('reasoning_tokens'):.0f}, ${mean('cost'):.5f} each; spent ${calls.cap.used():.4f} of ${cap_usd}")


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    (measure, stories), calls, lock = split(), _calls(cap_usd), threading.Lock()
    old = json.loads((OUT / "cumulate.json").read_text())["repeats"]
    releases, test = L.Reviews(), L.load({"test": measure})["test"]
    result = {"balanced": True, "items": [{k: x[k] for k in ("id", "group", "gold", "criterion")} for x in test],
              "books": {c: [None] * len(stories) for c in LEARNED} | {c: [r["alone"][p]["rules"] for r in old.values()] for c, p in OLD.items()},
              "log": {}, "labels": {}}

    def save(say):
        with lock:
            result["cost"] = calls.cap.used()
            (OUT / "lineage_start.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
            print(f"{say}, spent ${result['cost']:.3f}", flush=True)

    def learn(job):
        condition, n = job
        project, tag = Stories(condition), f"{condition}{n}"
        out = M.learn("stories", project, [], chunks(stories[n], condition), lambda ru, t: None,
                      lambda items, ru, t: calls.label(project, items, M.view(ru), f"{tag}/{t}"), calls.generate(project, tag), 1000 * n)
        result["books"][condition][n], result["log"][tag] = out["rules"], out["log"]
        save(f"[{tag}] {[r['accepted'] for r in out['log']]}, {len(out['rules'])} rules, learn " +
             ", ".join(f"{r['before']:.3f} -> {r['after']:.3f}" for r in out["log"]))

    def label(job):
        name, rules = job
        if rules or name == "none":
            got = calls.label(releases, test, M.view(rules), f"test/{name}")
            result["labels"][name] = got
            save(f"[{name}] measured, {got.count(None)} of {len(test)} without a label")
    try:
        with ThreadPoolExecutor(len(LEARNED) * len(stories)) as ex:
            list(ex.map(learn, [(c, n) for c in LEARNED for n in range(len(stories))]))
        with ThreadPoolExecutor(3) as ex:
            list(ex.map(label, [("none", [])] + [(f"{c}{n}", rules) for c in ORDER for n, rules in enumerate(result["books"][c])]))
    except (debate.CapReached, llm.BudgetExceeded) as e:
        print("stopped:", e)


########## report ##########

def measured(d, condition):
    """-> labels of every build; a build that ended without a rule answers like no Playbook. None when a build is missing."""
    out = [d["labels"].get(f"{condition}{n}" if rules else "none") if rules is not None else None for n, rules in enumerate(d["books"][condition])]
    return None if None in out else out


def rows(d, labels):
    ids = [x["id"] for x in d["items"]]
    return screen.rows_of({"balanced": True, "items": d["items"], "none": d["labels"]["none"], "builds": [{"test_ids": ids, "labels": l} for l in labels]})


def minus(plus, other):
    """Rows of one condition minus the rows of another, on the same releases."""
    by = {r["id"]: r["with"] for r in other}
    return [{**r, "gain": r["with"] - by[r["id"]]} for r in plus]


def decide(over_none, over_domain):
    """The two intervals (low, high) -> what was fixed before the run."""
    first = "the lineage helps" if over_none[0] > 0 else "the lineage hurts: stop here" if over_none[1] < 0 else "not shown that the lineage helps"
    return first, "better than a near domain" if over_domain[0] > 0 else "not shown to be better than a near domain"


def report():
    d = json.loads((OUT / "lineage_start.json").read_text())
    if "none" not in d["labels"] or not all(measured(d, c) for c in ("lineage", "domain")):
        return print("the run is not finished: no decision")
    items, none, value = d["items"], d["labels"]["none"], lambda r: r["gain"]
    names = [c for c in ORDER if measured(d, c)]
    print(f"{len({x['group'] for x in items})} releases, {len(items)} labels {dict(Counter(x['gold'] for x in items))}")
    print("score; found of the experts' Satisfactory / Not Satisfactory: all, " + ", ".join(L.CRITERIA))
    for name, labels in [("none", none)] + [(f"{c}{n}", l) for c in names for n, l in enumerate(measured(d, c))]:
        change = Counter((o == x["gold"], p == x["gold"]) for x, o, p in zip(items, none, labels) if o != p)
        print(f"  {name:10} {screen.score(items, labels, True):.3f}  " + "  ".join(" ".join(L.found(items, labels, c, g) for g in L.LABELS) for c in (None, *L.CRITERIA))
              + f"  fixed {change[False, True]} broken {change[True, False]}  no label {labels.count(None)}")
    by = {c: rows(d, measured(d, c)) for c in names}
    print("minus no Playbook, 95% interval")
    for c in names:
        print(f"  {c:32} score {sum(r['with'] for r in by[c]) / len(items):.3f}")
        L.line(c, by[c], value)
        for n, l in enumerate(measured(d, c)):
            L.line(f"  build {n}", rows(d, [l]), value)
    print("lineage minus the others")
    for c in names[1:]:
        L.line(f"lineage - {c}", minus(by["lineage"], by[c]), value)
    first, second = decide(debate.interval(by["lineage"], value), debate.interval(minus(by["lineage"], by["domain"]), value))
    print(f"-> {first}; {second}")
    print("mean score per criterion: none, " + ", ".join(names))
    for k in L.CRITERIA:
        own = lambda labels: screen.score(*zip(*[(x, p) for x, p in zip(items, labels) if x["criterion"] == k]), True)
        print(f"  {k:14}" + "  ".join(f"{sum(map(own, ls)) / len(ls):.3f}" for ls in [[none]] + [measured(d, c) for c in names]))
    for tag, log in sorted(d["log"].items()):
        print(f"-- {tag}: " + "; ".join(f"{r['n_seen']} labels {r['before']:.3f} -> {r['after']:.3f} {r['accepted']} ({r['n_rules']} rules)" for r in log))
        print("\n".join(f"  [{r['rid']}] {r['text']}" for r in d["books"][tag[:-1]][int(tag[-1])]) or "  (no Playbook)")
    print(f"cost ${d['cost']:.4f}")


def main(step, cap_usd):
    {"start-probe": lambda: probe(cap_usd), "start": lambda: run(cap_usd), "start-report": report}[step]()
