"""Does a carried Playbook help when the next project is of the same kind? (12-25)

sb/cumulate.py carried Playbooks between three unlike projects, and that hurt. Here both projects check health claims: HealthFC (claim and
evidence sentences -> supported / refuted / not enough information) and PubHealth (claim and a fact-checker's article -> true / false /
mixture / unproven). Everything else is the procedure of sb/cumulate.py: three rounds of 60 labels drawn at random, one revision per round,
all rules in the prompt with their origin, the same words for the generator, two repeats with other learning items.

  pubhealth -> healthfc   the main direction: a Playbook raised HealthFC by 5.6 points, so there is something to gain earlier or beyond
  healthfc -> pubhealth   second, as far as the cap reaches: whether PubHealth has room for a Playbook is unclear (+2.2, -0.8 to +5.2)

Fixed before the run, on HealthFC as the second project (both repeats, articles redrawn, 95%):
  start  score with the PubHealth Playbook, before any HealthFC label, minus no Playbook
  end    score after three rounds, carried minus per project
  "helps" = one of the two above 0 and the other not below 0; "hurts" = one below 0 and the other not above 0; else "no difference shown".
Also shown: speed (after one round), retention, PubHealth as the second project. The interval covers the items, not the spread between
builds, so the pairs are listed one by one.
Measured items: HealthFC the same 250 as in sb/cumulate.py (its per-project runs are read from there), PubHealth 250 claims that no
earlier step has touched. PubHealth is measured after rounds 1 and 3 only, to save calls.

  SB_BUDGET_USD=... ./run_debate_env.sh similar run [--cap 3.5]     # paid; needs runs/projects/cumulate.json; writes similar.json
  ./run_debate_env.sh similar report
"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

from . import cumulate as M, debate, llm, screen
from .common import read_jsonl
from .projects import OUT

TAG = "projects/similar"
FIRST, SECOND = ("pubhealth", "healthfc"), ("healthfc", "pubhealth")
RESERVE_USD = 0.25                                           # what open calls hold back near the cap


def load():
    p = screen.PubHealth()
    a, b, test = screen.take(p.load(), (screen.LEARN, screen.TEST, M.MEASURE))
    chunks = screen.take(a + b, [M.REVIEW] * M.ROUNDS * 2)
    return {"healthfc": M.load()["healthfc"],
            "pubhealth": (p, {r: (chunks[i * M.ROUNDS:(i + 1) * M.ROUNDS], test) for i, r in enumerate(M.REPEATS)})}


class SimilarCalls(M.MainCalls):
    tag, slots = TAG, threading.BoundedSemaphore(24)


def stage(calls, data, rep, name, start, tag):
    project, (chunks, test) = data[name][0], data[name][1][rep]

    def measure(rules, t):
        if name == "pubhealth" and t == "round2":
            return None
        return calls.label(project, test, M.view(rules), f"{tag}/{t}/measure")
    out = M.learn(name, project, start, chunks, measure, lambda items, ru, t: calls.label(project, items, M.view(ru), f"{tag}/{t}"),
                  calls.generate(project, tag), 1000 * M.REPEATS.index(rep))
    print(f"[{tag}] {name}: {[l['accepted'] for l in out['log']]}, {len(out['rules'])} rules, spent ${calls.cap.used():.3f}", flush=True)
    return out


def follow(calls, data, rep, order, alone):
    """The second project of an order, and the first one measured again with the final Playbook."""
    one, two = order
    tag = f"{rep}/{one}-first"
    out = stage(calls, data, rep, two, alone[one]["rules"], tag)
    project, (_, test) = data[one][0], data[one][1][rep]
    earlier = {one: calls.label(project, test, M.view(out["rules"]), f"{tag}/after-{two}/measure")}
    return [{"project": one, **alone[one], "earlier": {}}, {"project": two, **out, "earlier": earlier}]


def run(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, data, old = SimilarCalls(debate.Cap(cap_usd, before=before)), load(), json.loads((OUT / "cumulate.json").read_text())
    for r in M.REPEATS:
        assert [x["id"] for x in data["healthfc"][1][r][1]] == [x["id"] for x in old["items"]["healthfc"][r]]
    result = {"items": {n: {r: [{k: x[k] for k in ("id", "group", "gold")} for x in d[r][1]] for r in M.REPEATS} for n, (_, d) in data.items()},
              "repeats": {r: {"alone": {"healthfc": old["repeats"][r]["alone"]["healthfc"]}, "orders": {}} for r in M.REPEATS}}

    def save():
        result["cost"] = calls.cap.used()
        (OUT / "similar.json").write_text(json.dumps(result, ensure_ascii=False))

    def each(f, reps):
        with ThreadPoolExecutor(len(reps)) as ex:
            return dict(zip(reps, ex.map(f, reps)))
    for r, v in each(lambda r: stage(calls, data, r, "pubhealth", [], f"{r}/alone"), M.REPEATS).items():
        result["repeats"][r]["alone"]["pubhealth"] = v
    save()
    one = calls.cap.used() / len(M.REPEATS)                  # what a PubHealth stage costs
    for r, v in each(lambda r: follow(calls, data, r, FIRST, result["repeats"][r]["alone"]), M.REPEATS).items():
        result["repeats"][r]["orders"]["-".join(FIRST)] = v
    save()
    for r in M.REPEATS:
        left = cap_usd - calls.cap.used()
        if left < 1.15 * one + RESERVE_USD:
            print(f"{'-'.join(SECOND)} {r} not started: ${left:.2f} left, a PubHealth stage cost ${one:.2f}")
            break
        result["repeats"][r]["orders"]["-".join(SECOND)] = follow(calls, data, r, SECOND, result["repeats"][r]["alone"])
        save()
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


########## report ##########

def verdict(start, end):
    """start, end: (low, high)"""
    up, down = [lo > 0 for lo, _ in (start, end)], [hi < 0 for _, hi in (start, end)]
    return "helps" if any(up) and not any(down) else "hurts" if any(down) and not any(up) else "no difference shown"


def report():
    result = json.loads((OUT / "similar.json").read_text())
    comp = {**M.comparisons(result), "retention": M.retention(result)}
    main = {k: M.interval([p for p in comp[k] if p["project"] == "healthfc"]) for k in ("start", "end")}
    print("fixed criterion, pubhealth -> healthfc: carrying", verdict(main["start"], main["end"]), "(the pooled lines below are for reference)")
    M.show(comp)
    print("curves: before any review, after rounds 1, 2, 3; [origin of the final rules]")
    for rep, r in result["repeats"].items():
        for key, runs in [("per project", [{"project": k, **v} for k, v in r["alone"].items()]), *((o, s[1:]) for o, s in r["orders"].items())]:
            for st in runs:
                items = result["items"][st["project"]][rep]
                print(f"  {rep} {key:20} {st['project']:10}", [l and round(sum(M.values(items, l, False)) / len(items), 3) for l in st["curve"]],
                      [l["accepted"] for l in st["log"]], ["+".join(x["from"]) for x in st["rules"]])
    print(f"cost ${result['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
