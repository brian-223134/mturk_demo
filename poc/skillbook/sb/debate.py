"""Two ways to decide which labels the AI keeps, on HealthFC (12-24): a debate, or three labelers with the same label and reason.

First labels: primary, debater and judge model each label the item (reason first), then grade it 1-10 in a second turn.
  debate    one model argues for the primary label and, separately, against it; the judge model reads both sides, labels
            again and grades itself. Kept when the label survives and the new grade reaches tau.
  rejudge   control: the judge model's own first label and grade, without a debate. If debate is not better than this,
            the gain comes from a second look and not from the arguments.
  agree     the three first labels are the same
  reason    agree + a shared evidence sentence + the same kind of basis
  both10    the rule used so far: primary and judge model both at 10
Both debaters are one model, and the judge is another one. The AI label is always the primary label.

  ./run_debate_env.sh split                      # sizes and label counts of the parts (no API calls)
  ./run_debate_env.sh probe [--n 12] [--cap 0.05]   # paid, seed items only, stops before the cap -> runs/hfc/probe.json
  ./run_debate_env.sh rounds [--cap 0.6]         # paid, the 400 round items (never the holdout) -> runs/hfc/rounds.json
  ./run_debate_env.sh report                     # compare the rules on them (no API calls)

The comparison was fixed before the 400 items were run: every rule gets a threshold t (1-10), t is the one that keeps the
most labels with miss <= 1% on four rounds, and it is applied to the fifth. The five held-out rounds are added up.
"""
import argparse
import json
import random
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from . import hfc, llm
from .common import _MODELS, LABEL_BASE, LABELERS, PRIMARY, RUNS, read_jsonl

OUT = RUNS / "hfc"
TAU = 10
MISS_LIMIT = 0.01
ROUNDS = [p for p in hfc.PARTS if p.startswith("r")]
DEBATER = list(LABELERS)[1] if len(LABELERS) > 1 else PRIMARY
JUDGE = "judge" if "judge" in _MODELS else next(iter(_MODELS.get("candidates") or {}), PRIMARY)   # "judge" in models.local.json
MAX_CALL_USD = 0.003          # more than one call can cost here (1,500 output tokens, about 2,500 input tokens)


def settings(key):
    if key in LABELERS:
        return LABELERS[key]
    if key in (_MODELS.get("listeners") or {}):                # audio models: a setting that a provider lacks is null in the file and left out
        return {k: v for k, v in {**LABEL_BASE, **_MODELS["listeners"][key]}.items() if v is not None}
    return {**(_MODELS["judge"] if key == "judge" else _MODELS["candidates"][key]), **LABEL_BASE}


class CapReached(RuntimeError):
    pass


class Cap:
    """Spending limit for one run. Reserves the largest possible cost before each call, so parallel calls cannot pass it."""

    def __init__(self, usd, spent=llm.total_spent, before=0.0):       # before: already spent on the same run earlier
        self.usd, self.spent, self.start, self.open, self.lock = usd, spent, spent() - before, 0, threading.Lock()

    def used(self):
        return self.spent() - self.start

    @contextmanager
    def hold(self, usd=MAX_CALL_USD):
        with self.lock:
            if self.used() + self.open + usd > self.usd + 1e-12:
                raise CapReached(f"cap ${self.usd} reached (used ${self.used():.4f})")
            self.open += usd
        try:
            yield
        finally:
            with self.lock:
                self.open -= usd


########## one item ##########

def _temporary(e):
    """Worth asking again. A cut answer is not: the same request is cut again and billed again."""
    s = str(e)
    return "cut output" not in s and ("HTTP 4" not in s or "HTTP 408" in s or "HTTP 429" in s)


def caller(cap, tag, log, tries=1, usd=MAX_CALL_USD):
    def ask(key, role, messages):
        for left in range(tries - 1, -1, -1):
            try:
                with cap.hold(usd):
                    raw, meta = llm.chat(messages, settings(key), f"{tag}/{role}/{key}", retries=1)
                break
            except llm.LLMError as e:
                if not left or not _temporary(e):
                    raise
        log.append({"role": role, "key": key, "cached": meta["cached"], **meta["usage"]})
        return raw
    return ask


def label_and_grade(ask, key, role, prompt, x):
    first = [{"role": "user", "content": prompt}]
    raw = ask(key, role, first)
    out = hfc.parse_label(raw, x)
    if out["label"]:
        out["grade"] = hfc.parse_grade(ask(key, role + "_grade", first + [
            {"role": "assistant", "content": raw}, {"role": "user", "content": hfc.grade_prompt()}]))
    return {"grade": None, **out}


def run_item(ask, x, rules=()):
    r = {"id": x["id"], "gold": x["gold"], "first": {}, "support": None, "oppose": None, "judge": None}
    for key in dict.fromkeys((PRIMARY, DEBATER, JUDGE)):
        r["first"][key] = label_and_grade(ask, key, "label", hfc.label_prompt(x, rules), x)
    label = r["first"][PRIMARY]["label"]
    if label is None:
        return r
    for side, prompt in (("support", hfc.support_prompt), ("oppose", hfc.oppose_prompt)):
        r[side] = hfc.parse_side(ask(DEBATER, side, [{"role": "user", "content": prompt(x, label, rules)}]), x)
    if sides_ok(r):
        r["judge"] = label_and_grade(ask, JUDGE, "judge", hfc.judge_prompt(x, r["support"], r["oppose"], rules), x)
    return r


def sides_ok(r):
    """Each side argued for the position it was given."""
    label, s, o = r["first"][PRIMARY]["label"], r["support"], r["oppose"]
    return bool(s and o and s["argument"] and o["argument"] and s["label"] == label and o["label"] not in (None, label))


########## which labels the AI keeps ##########

def _agree(r):
    labels = {f["label"] for f in r["first"].values()}
    return len(labels) == 1 and None not in labels


def _same_reason(r):
    fs = list(r["first"].values())
    return (_agree(r) and bool(set.intersection(*(set(f["evidence"]) for f in fs)))
            and len({f["basis"] for f in fs}) == 1 and fs[0]["basis"] is not None)


def _holds(r, other, tau):
    """Another look gives the primary label again, with a grade of at least tau."""
    return bool(other) and other["label"] is not None and other["label"] == r["first"][PRIMARY]["label"] and (other["grade"] or 0) >= tau


RULES = {
    "both10": lambda r, tau: all((r["first"][k]["grade"] or 0) >= 10 for k in (PRIMARY, JUDGE)),
    "agree": lambda r, tau: _agree(r),
    "reason": lambda r, tau: _same_reason(r),
    "rejudge": lambda r, tau: _holds(r, r["first"][JUDGE], tau),
    "debate": lambda r, tau: _holds(r, r["judge"], tau),
}


def score(records, tau=TAU):
    """miss = wrong labels the AI kept / all labels."""
    n, out = len(records), {}
    for name, keep in RULES.items():
        kept = [r for r in records if r["first"][PRIMARY]["label"] is not None and keep(r, tau)]
        wrong = sum(r["first"][PRIMARY]["label"] != r["gold"] for r in kept)
        out[name] = {"n": n, "kept": len(kept), "wrong": wrong, "miss": wrong / n if n else None}
    return out


########## the comparison on the round items ##########

def _all_grades(r, tau):
    return all((f["grade"] or 0) >= tau for f in r["first"].values())


COMPARED = {
    "both": lambda r, t: all((r["first"][k]["grade"] or 0) >= t for k in (PRIMARY, JUDGE)),      # the rule used so far, any t
    "agree": lambda r, t: _agree(r) and _all_grades(r, t),
    "reason": lambda r, t: _same_reason(r) and _all_grades(r, t),
    "rejudge": lambda r, t: _holds(r, r["first"][JUDGE], t),
    "debate": lambda r, t: _holds(r, r["judge"], t),
    "agree+debate": lambda r, t: _agree(r) and _holds(r, r["judge"], t),
}
KEEP_NONE = 11


def _wrong(r):
    return r["first"][PRIMARY]["label"] != r["gold"]


def kept(records, keep, t):
    return [r for r in records if r["first"][PRIMARY]["label"] is not None and keep(r, t)]


def pick_threshold(records, keep, limit=MISS_LIMIT):
    """The threshold that keeps the most labels with miss <= limit; the higher one on a tie; KEEP_NONE if there is none."""
    ok = [(len(k), t) for t in range(1, 11) for k in [kept(records, keep, t)] if sum(map(_wrong, k)) <= limit * len(records)]
    n, t = max(ok, default=(0, KEEP_NONE))
    return t if n else KEEP_NONE


def held_out(records, keep, limit=MISS_LIMIT):
    """-> (kept records, {round: threshold}). Each round uses the threshold picked on the other rounds."""
    out, taus = [], {}
    for p in sorted({r["part"] for r in records}):
        taus[p] = pick_threshold([r for r in records if r["part"] != p], keep, limit)
        out += kept([r for r in records if r["part"] == p], keep, taus[p])
    return out, taus


def interval(records, value, n=2000, seed=0):
    """95% bootstrap interval of sum(value) / number of items, drawing whole articles."""
    groups = {}
    for r in records:
        groups.setdefault(r["group"], []).append(value(r))
    g, rng, draws = [(sum(v), len(v)) for v in groups.values()], random.Random(seed), []
    for _ in range(n):
        s = rng.choices(g, k=len(g))
        draws.append(sum(a for a, _ in s) / sum(b for _, b in s))
    draws.sort()
    return draws[int(.025 * n)], draws[int(.975 * n) - 1]


def report():
    records = json.loads((OUT / "rounds.json").read_text())["records"]
    n = len(records)
    print(f"{n} items, gold {dict(Counter(r['gold'] for r in records))}")
    for k in records[0]["first"]:
        f = [r["first"][k] for r in records]
        print(f"  {k:6} accuracy {sum(a['label'] == r['gold'] for a, r in zip(f, records)) / n:.3f}  "
              f"grades {dict(sorted(Counter(a['grade'] or 0 for a in f).items()))}")
    seen = [r for r in records if r["judge"]]
    print(f"  after the debate ({len(seen)} verdicts) accuracy {sum(r['judge']['label'] == r['gold'] for r in seen) / len(seen):.3f}  "
          f"grades {dict(sorted(Counter(r['judge']['grade'] or 0 for r in seen).items()))}")
    for title, other in (("debate", lambda r: r["judge"]), ("rejudge", lambda r: r["first"][JUDGE])):
        for wrong in (True, False):
            xs = [r for r in records if _wrong(r) == wrong and other(r)]
            print(f"  {title}: changed {sum(other(r)['label'] != r['first'][PRIMARY]['label'] for r in xs)} of {len(xs)} "
                  f"{'wrong' if wrong else 'right'} first labels")
    print("\nkept / wrong at each threshold")
    for name, keep in COMPARED.items():
        cells = [(k := kept(records, keep, t), f"{len(k)}/{sum(map(_wrong, k))}")[1] for t in range(5, 11)]
        print(f"  {name:13}" + "".join(f"{c:>9}" for c in cells))
    print("\nthreshold from the other four rounds, miss limit", MISS_LIMIT)
    for name, keep in COMPARED.items():
        k, taus = held_out(records, keep)
        ids, w = {r["id"] for r in k}, sum(map(_wrong, k))
        lo, hi = interval(records, lambda r: r["id"] in ids)
        mlo, mhi = interval(records, lambda r: r["id"] in ids and _wrong(r))
        print(f"  {name:13} kept {len(k):3} ({len(k) / n:.1%}, {lo:.1%}-{hi:.1%})  wrong {w}  miss {w / n:.2%} ({mlo:.2%}-{mhi:.2%})  "
              f"thresholds {list(taus.values())}")


########## commands ##########

def show_split():
    for part, xs in hfc.split(hfc.load()).items():
        print(f"{part:8} {len(xs):4}", dict(Counter(x["gold"] for x in xs)))


def probe(n, cap_usd):
    records = run(hfc.split(hfc.load())["seed"][:n], "probe", Cap(cap_usd), workers=4)
    for name, s in score(records).items():
        print(f"{name:8} kept {s['kept']}/{s['n']}  wrong {s['wrong']}")


def rounds(cap_usd):
    parts = hfc.split(hfc.load())
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith("hfc/rounds/"))
    run([{**x, "part": p} for p in ROUNDS for x in parts[p]], "rounds", Cap(cap_usd, before=before), workers=16, tries=4)


def run(xs, name, cap, workers, tries=1):
    """Run the items and write runs/hfc/<name>.json. Answers are cached, so a stopped run continues where it was."""
    log = []
    ask = caller(cap, f"hfc/{name}", log, tries)

    def one(x):
        try:
            return {**run_item(ask, x), "group": x["group"], "part": x.get("part")}, None
        except (CapReached, llm.BudgetExceeded, llm.LLMError) as e:
            return None, f"{x['id']}: {type(e).__name__}: {str(e)[:200]}"

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, xs))
    records, errors = [r for r, _ in res if r], [e for _, e in res if e]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps({"records": records, "errors": errors, "calls": log, "cost": cap.used()},
                                               ensure_ascii=False, indent=1))
    roles = {}
    for c in log:
        t = roles.setdefault(f"{c['role']}/{c['key']}", Counter())
        t.update(calls=1, prompt=c["prompt_tokens"] or 0, out=c["completion_tokens"] or 0, cost=c["cost"] or 0,
                 reasoning=c["reasoning_tokens"] or 0)
    for k, t in sorted(roles.items()):
        print(f"{k:22} {t['calls']:3} calls  in {t['prompt'] / t['calls']:6.0f}  out {t['out'] / t['calls']:5.0f}  "
              f"reasoning {t['reasoning']}  ${t['cost']:.5f}")
    print(f"items {len(records)}/{len(xs)}, {len(errors)} errors {errors[:5]}, cost ${cap.used():.4f} of ${cap.usd}")
    return records


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("split")
    p = sub.add_parser("probe")
    p.add_argument("--n", type=int, default=12)
    p.add_argument("--cap", type=float, default=0.05)
    r = sub.add_parser("rounds")
    r.add_argument("--cap", type=float, default=0.6)
    sub.add_parser("report")
    b = sub.add_parser("book")                        # sb/hfc_book.py: does a Playbook raise accuracy here
    b.add_argument("step", choices=("build", "test", "report", "noexpl", "noexpl-report"))
    b.add_argument("--cap", type=float, default=0.6)
    d = sub.add_parser("decide")                      # sb/decide.py: decision models as a check on the AI's label
    d.add_argument("step", choices=("run", "report", "confirm"))
    d.add_argument("--cap", type=float, default=0.4)
    g = sub.add_parser("grow")                        # sb/grow.py: the Playbook over five rounds
    g.add_argument("step", choices=("run", "report"))
    g.add_argument("--cap", type=float, default=5)
    e = sub.add_parser("transfer")                    # sb/decide_ext.py: the decision-model check on FRANK and LFQA
    e.add_argument("step", choices=("run", "report"))
    e.add_argument("--cap", type=float, default=0.3)
    q = sub.add_parser("prep")                        # sb/projects.py: before the per-project / cumulative comparison
    q.add_argument("step", choices=("run", "report"))
    q.add_argument("--cap", type=float, default=1.5)
    c = sub.add_parser("screen")                      # sb/screen.py: candidate projects for that comparison
    c.add_argument("step", choices=("run", "report"))
    c.add_argument("--cap", type=float, default=1.6)
    m = sub.add_parser("cumulate")                    # sb/cumulate.py: one Playbook per project against a carried one
    m.add_argument("step", choices=("run", "report", "own", "own-report"))
    m.add_argument("--cap", type=float, default=13)
    s = sub.add_parser("similar")                     # sb/similar.py: carrying between two projects of the same kind
    s.add_argument("step", choices=("run", "report"))
    s.add_argument("--cap", type=float, default=3.5)
    n = sub.add_parser("principles")                  # sb/principles.py: rules rewritten without label names for the next project
    n.add_argument("step", choices=("run", "report"))
    n.add_argument("--cap", type=float, default=1.0)
    i = sub.add_parser("inherit")                     # sb/inherit.py: expert labels a task needs when it starts with the other tasks' Playbooks
    i.add_argument("step", choices=("run", "report"))
    i.add_argument("--cap", type=float, default=5)
    k = sub.add_parser("medcalc")                     # sb/medcalc.py: expert knowledge and edge cases on a task with a numeric answer
    k.add_argument("step", choices=("probe", "run", "report", "main", "main-report"))
    k.add_argument("--cap", type=float)
    h = sub.add_parser("headroom")                    # sb/headroom.py: is there room for knowledge that is not in the book
    h.add_argument("step", choices=("run", "report"))
    h.add_argument("--cap", type=float, default=0.5)
    w = sub.add_parser("speech")                      # sb/speech.py: can the labelers hear a wrong sound
    w.add_argument("step", choices=("run", "recheck", "report", "grow", "grow-report"))
    w.add_argument("--cap", type=float, default=0.5)
    e = sub.add_parser("endoscapes")                  # sb/endoscapes.py: can the labelers judge surgical frames
    e.add_argument("step", choices=("run", "compare", "report"))
    e.add_argument("--cap", type=float, default=0.5)
    q = sub.add_parser("huqin")                       # sb/huqin.py: can the labelers name a playing technique, from which input
    q.add_argument("step", choices=("run", "compare", "report", "grow", "grow-report"))
    q.add_argument("--cap", type=float, default=0.5)
    v = sub.add_parser("sapsucker")                   # sb/sapsucker.py: can the labelers name a bird, by ear or from the spectrogram
    v.add_argument("step", choices=("run", "report"))
    v.add_argument("--cap", type=float, default=0.5)
    f = sub.add_parser("lineage")                     # sb/lineage.py: room for a Playbook on news releases, before the lineage comparison
    f.add_argument("step", choices=("probe", "run", "report", "start-probe", "start", "start-report",
                                     "speed-probe", "speed", "speed-report"))                      # sb/lineage.py, lineage_start.py, lineage_speed.py
    f.add_argument("--cap", type=float, default=1.0)
    b = sub.add_parser("beans")                       # sb/beans.py: can the labelers read photos, and is there room for a Playbook
    b.add_argument("step", choices=("run", "report", "grow", "grow-report", "route", "route-report"))      # sb/beans.py, beans_grow.py, beans_route.py
    b.add_argument("--cap", type=float, default=0.5)
    a = ap.parse_args()
    if a.cmd == "speech":
        from . import speech, speech_grow
        if a.step.startswith("grow"):
            return speech_grow.run(a.cap) if a.step == "grow" else speech_grow.report()
        return speech.report() if a.step == "report" else speech.run(a.cap, again=a.step == "recheck")
    if a.cmd == "endoscapes":
        from . import endoscapes
        return endoscapes.report() if a.step == "report" else getattr(endoscapes, a.step)(a.cap)
    if a.cmd == "huqin":
        from . import huqin, huqin_grow
        if a.step.startswith("grow"):
            return huqin_grow.run(a.cap) if a.step == "grow" else huqin_grow.report()
        return huqin.report() if a.step == "report" else getattr(huqin, a.step)(a.cap)
    if a.cmd == "sapsucker":
        from . import sapsucker
        return sapsucker.run(a.cap) if a.step == "run" else sapsucker.report()
    if a.cmd == "lineage":
        from . import lineage, lineage_speed, lineage_start
        return {"start": lineage_start, "speed": lineage_speed}.get(a.step.split("-")[0], lineage).main(a.step, a.cap)
    if a.cmd == "beans":
        from . import beans, beans_grow, beans_route
        return {"run": lambda: beans.run(a.cap), "report": beans.report, "grow": lambda: beans_grow.run(a.cap), "grow-report": beans_grow.report,
                "route": lambda: beans_route.run(a.cap), "route-report": beans_route.report}[a.step]()
    if a.cmd == "headroom":
        from . import headroom
        return headroom.run(a.cap) if a.step == "run" else headroom.report()
    if a.cmd == "medcalc":
        from . import medcalc
        return medcalc.main(a.step, a.cap)
    if a.cmd == "inherit":
        from . import inherit
        return inherit.main(a.step, a.cap)
    if a.cmd == "principles":
        from . import principles
        return principles.main(a.step, a.cap)
    if a.cmd == "similar":
        from . import similar
        return similar.main(a.step, a.cap)
    if a.cmd == "cumulate":
        from . import cumulate
        return cumulate.main(a.step, a.cap)
    if a.cmd == "screen":
        from . import screen
        return screen.main(a.step, a.cap)
    if a.cmd == "prep":
        from . import projects
        return projects.main(a.step, a.cap)
    if a.cmd == "transfer":
        from . import decide_ext
        return decide_ext.main(a.step, a.cap)
    if a.cmd == "grow":
        from . import grow
        return grow.main(a.step, a.cap)
    if a.cmd == "decide":
        from . import decide
        return decide.main(a.step, a.cap)
    if a.cmd == "book":
        from . import hfc_book
        return hfc_book.main(a.step, a.cap)
    {"split": show_split, "report": report, "rounds": lambda: rounds(a.cap), "probe": lambda: probe(a.n, a.cap)}[a.cmd]()


if __name__ == "__main__":
    main()
