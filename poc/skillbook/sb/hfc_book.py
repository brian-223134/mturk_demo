"""Does a Playbook raise accuracy on HealthFC at all? The check before the growth experiment (12-24).

  build   Playbook from seed + r1 + r2 (210 items): the procedure and prompts of sb/ext_book.py (edit -> relabel -> accept,
          else repair, two rounds). The generator also reads the experts' explanations; a labeler never does.
  test    r3 + r4 + r5 (240 items the Playbook has not seen): three labelers with the Playbook, against their saved
          answers without it. The holdout (300) is not touched.
  report  fixed before the run: the result is the accuracy gain of the primary labeler on the 240 items. "Raised" means that
          the 95% interval (articles redrawn) is above 0. The label + reason rule with and without the Playbook is secondary.

  noexpl  the same build with the experts' explanations left out: labels only (does the gain come from the explanations?)
          Two builds that differ in the draw of the shown items; the second only if at least $0.28 of the cap is left.
          Fixed before the run: "explanations matter" = 95% interval of (gain with - mean gain without) above 0.

  ./run_debate_env.sh book build [--cap 0.6] | book test [--cap 0.6] | book report      # the cap covers build + test together
"""
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import debate, hfc, llm
from .common import GENERATOR, PRIMARY, read_jsonl
from .debate import OUT
from .ext_book import _template, apply_edits, fill, numbered, show_skillbook

LEARN, TEST = ("seed", "r1", "r2"), ("r3", "r4", "r5")
MAX_MIS, MAX_COR = 40, 40
GEN = {**GENERATOR, "max_tokens": 8000}
MAX_GEN_USD = 0.15
TAG = "hfc/book"
NO_TAG = "hfc/noexpl"
FOR_GENERATOR = ("\n\n(For you only: the annotator sees the claim and the evidence sentences. The expert explanation below each item is "
                 "not shown to the annotator, so a rule must be usable from the claim and the evidence sentences alone.)")


########## build ##########

def shown(x, lines, explain=True):
    return "\n".join([hfc.item_text(x), "", *lines] + ([f"expert explanation: {x['explanation']}"] if explain else []))


def labelled(x, pred, explain=True):
    return shown(x, [f"annotator label: {pred}", f"expert label: {x['gold']}"], explain)


def pick_items(items, preds, seed):
    """Up to 40 mislabeled items, and up to 40 correct ones: those of the same articles first, then a random draw."""
    rng = random.Random(seed)
    wrong = [i for i, x in enumerate(items) if preds[i] != x["gold"]]
    wrong = sorted(rng.sample(wrong, min(MAX_MIS, len(wrong))))
    near = {items[i]["group"] for i in wrong}
    right = [i for i, x in enumerate(items) if preds[i] == x["gold"]]
    rng.shuffle(right)
    right = sorted(sorted(right, key=lambda i: items[i]["group"] not in near)[:MAX_COR])
    return wrong, right


def error_summary(items, preds):
    n, ok = len(items), sum(p == x["gold"] for p, x in zip(preds, items))
    cnt = Counter((p, x["gold"]) for p, x in zip(preds, items) if p != x["gold"])
    return "\n".join([f"Agreement with the experts: {ok} of {n} labels ({ok / n:.1%})."]
                     + [f"Annotator {p} where the experts said {g}: {m}" for (p, g), m in cnt.most_common()])


def build(items, label_all, generate, say=print, explain=True, draw=0):
    """label_all(rules, round) -> labels; generate(prompt, round) -> {"edits": [...]}."""
    instr = hfc.INSTR + (FOR_GENERATOR if explain else "")

    def score(preds):
        return sum(p == x["gold"] for p, x in zip(preds, items)) / len(items)

    preds = label_all([], "0")
    best = first = {"rules": [], "preds": preds, "score": score(preds), "round": "0"}
    log, candidates, rejected = [{"round": "0", "score": best["score"], "n_rules": 0}], [], []
    say(f"round 0 (no Playbook): {best['score']:.3f}")

    def attempt(base, prompt, name):
        reply = generate(prompt, name)
        rules, applied, notes = apply_edits(base, reply["edits"])
        p = label_all(rules, name)
        cand = {"rules": rules, "preds": p, "score": score(p), "round": name, "applied": applied}
        candidates.append(cand)
        ok = cand["score"] > best["score"]
        log.append({"round": name, "score": cand["score"], "accepted": ok, "n_rules": len(rules), "notes": notes,
                    "diagnosis": reply.get("diagnosis")})
        say(f"round {name}: {len(rules)} rules, {cand['score']:.3f} ({'accepted' if ok else 'rejected'})")
        return cand, ok

    for rnd in (1, 2):
        wrong, right = pick_items(items, best["preds"], rnd + draw)
        cand, ok = attempt(best["rules"], fill(
            _template("skillbook_edit_prompt.md"), TASK_INSTRUCTIONS=instr,
            CURRENT_SKILLBOOK=show_skillbook(best["rules"]), ERROR_SUMMARY=error_summary(items, best["preds"]),
            MISLABELED_ITEMS=numbered([(i, labelled(items[i], best["preds"][i], explain)) for i in wrong]),
            CORRECT_ITEMS=numbered([(i, labelled(items[i], best["preds"][i], explain)) for i in right], "C"),
            REJECTED_EDITS=json.dumps(rejected, ensure_ascii=False, indent=1) if rejected else "(none)"), str(rnd))
        if not ok:
            old, new, tried = best["preds"], cand["preds"], cand["applied"]
            fixed = [(i, labelled(x, new[i], explain)) for i, x in enumerate(items) if old[i] != x["gold"] == new[i]]
            broken = [(i, shown(x, [f"label before: {old[i]}", f"label after: {new[i]}", f"expert label: {x['gold']}"], explain))
                      for i, x in enumerate(items) if old[i] == x["gold"] != new[i]]
            cand, ok = attempt(cand["rules"], fill(
                _template("repair_prompt.md"), TASK_INSTRUCTIONS=instr, SKILLBOOK=show_skillbook(cand["rules"]),
                FIXED_ITEMS=numbered(fixed[:MAX_MIS], "F"), BROKEN_ITEMS=numbered(broken[:MAX_MIS], "B")), f"{rnd}fix")
            if not ok:
                rejected += tried
        if ok:
            best = cand
    final = best if best["rules"] else max(candidates, key=lambda c: c["score"])
    return {"final_round": final["round"], "accepted": bool(best["rules"]), "learn_score": final["score"], "learn_score_without": first["score"],
            "rounds": log, "rules": final["rules"]}


########## calls ##########

def _parts(names):
    parts = hfc.split(hfc.load())
    return [{**x, "part": p} for p in names for x in parts[p]]


def _cap(usd):
    return debate.Cap(usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))


def _map(fn, xs, workers=16):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, xs))


def _callers(items, cap, tag):

    def label_all(rules, name):
        ask = debate.caller(cap, f"{tag}/r{name}", [], tries=4)

        def one(x):
            try:
                return hfc.parse_label(ask(PRIMARY, "label", [{"role": "user", "content": hfc.label_prompt(x, rules)}]), x)["label"]
            except llm.BudgetExceeded:
                raise
            except llm.LLMError as e:
                print("  no label:", x["id"], str(e)[:150])
                return None
        return _map(one, items)

    def generate(prompt, name):
        (OUT / f"{tag.split('/', 1)[1].replace('/', '_')}_prompt_{name}.md").write_text(prompt, encoding="utf-8")
        for n in range(2):                                   # a reply without usable JSON is asked once more
            with cap.hold(MAX_GEN_USD):
                raw, _ = llm.chat([{"role": "user", "content": prompt}], {**GEN, **({"user": "retry"} if n else {})},
                                  f"{tag}/gen/{name}", retries=1)
            try:
                obj = llm.parse_json(raw)
                if isinstance(obj.get("edits"), list):
                    return obj
            except ValueError:
                pass
        raise llm.LLMError("the generator gave no edits")
    return label_all, generate


def run_build(cap_usd):
    items, cap = _parts(LEARN), _cap(cap_usd)
    label_all, generate = _callers(items, cap, TAG)
    book = build(items, label_all, generate)
    (OUT / "book.json").write_text(json.dumps(book, ensure_ascii=False, indent=1))
    print(show_skillbook(book["rules"]))
    print(f"cost of build + test so far ${cap.used():.4f} of ${cap_usd}")


def run_test(cap_usd):
    items, rules, cap = _parts(TEST), json.loads((OUT / "book.json").read_text())["rules"], _cap(cap_usd)
    ask = debate.caller(cap, f"{TAG}/test", [], tries=4)
    keys = dict.fromkeys((PRIMARY, debate.DEBATER, debate.JUDGE))

    def one(x):
        first = {k: debate.label_and_grade(ask, k, "label", hfc.label_prompt(x, rules), x) for k in keys}
        return {"id": x["id"], "gold": x["gold"], "group": x["group"], "part": x["part"], "first": first, "judge": None}
    records = _map(one, items, workers=32)
    (OUT / "book_test.json").write_text(json.dumps({"records": records, "rules": rules}, ensure_ascii=False, indent=1))
    print(f"{len(records)} items, cost of build + test ${cap.used():.4f} of ${cap_usd}")


def run_noexpl(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(NO_TAG + "/"))
    items, test, cap, out = _parts(LEARN), _parts(TEST), debate.Cap(cap_usd, before=before), []
    for n in range(2):
        if n and cap.usd - cap.used() < 0.28:
            print("no budget for the second build")
            break
        label_all, generate = _callers(items, cap, f"{NO_TAG}/{n}")
        book = build(items, label_all, generate, explain=False, draw=100 * n)
        label_test, _ = _callers(test, cap, f"{NO_TAG}/{n}/test")
        out.append({"book": book, "ids": [x["id"] for x in test], "labels": label_test(book["rules"], "final")})
        (OUT / "book_noexpl.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
        print(show_skillbook(book["rules"]), f"\ncost ${cap.used():.4f} of ${cap_usd}", flush=True)
    noexpl_report()


########## report ##########

def explained(before, with_, without):
    """Per item: change with explanations, mean change without, and the difference. before / with_: records; without: [{id: label}]."""
    first = {r["id"]: r["first"][PRIMARY]["label"] for r in before}
    out = []
    for r in with_:
        ok = lambda label: label == r["gold"]
        base, a = ok(first[r["id"]]), ok(r["first"][PRIMARY]["label"])
        each = [ok(w[r["id"]]) - base for w in without]
        out.append({"group": r["group"], "with": a - base, "each": each, "without": sum(each) / len(each),
                    "diff": a - base - sum(each) / len(each), "base": base})
    return out


def noexpl_report():
    builds, after = json.loads((OUT / "book_noexpl.json").read_text()), json.loads((OUT / "book_test.json").read_text())["records"]
    rows = explained(json.loads((OUT / "rounds.json").read_text())["records"], after, [dict(zip(b["ids"], b["labels"])) for b in builds])
    n, base = len(rows), sum(r["base"] for r in rows) / len(rows)
    print(f"{n} items the Playbook has not seen, accuracy without a Playbook {base:.3f}")
    for i, b in enumerate(builds):
        print(f"  build {i + 1}: {len(b['book']['rules'])} rules, round {b['book']['final_round']}, accepted {b['book']['accepted']}, "
              f"learn {b['book']['learn_score_without']:.3f} -> {b['book']['learn_score']:.3f}, no label {b['labels'].count(None)}")
    for name, value in [("with explanations", lambda r: r["with"]), *((f"labels only, build {i + 1}", lambda r, i=i: r["each"][i]) for i in range(len(builds))),
                        ("labels only, mean", lambda r: r["without"]), ("difference", lambda r: r["diff"])]:
        g, (lo, hi) = sum(map(value, rows)) / n, debate.interval(rows, value)
        print(f"  {name:22} {g:+.1%} ({lo:+.1%} to {hi:+.1%})")
    print("  ->", "explanations matter" if lo > 0 else "not shown")


def paired(without, with_, key):
    """Items in the same order, with the change in correctness (-1, 0, 1) of one labeler."""
    by = {r["id"]: r for r in without}
    return [{**r, "before": by[r["id"]]["first"][key]["label"], "after": r["first"][key]["label"],
             "gain": (r["first"][key]["label"] == r["gold"]) - (by[r["id"]]["first"][key]["label"] == r["gold"])} for r in with_]


def report():
    after = json.loads((OUT / "book_test.json").read_text())["records"]
    ids = {r["id"] for r in after}
    before = [r for r in json.loads((OUT / "rounds.json").read_text())["records"] if r["id"] in ids]
    assert len(before) == len(after)
    n = len(after)
    for key in after[0]["first"]:
        ps = paired(before, after, key)
        lo, hi = debate.interval(ps, lambda r: r["gain"])
        print(f"{key:6} accuracy {sum(r['before'] == r['gold'] for r in ps) / n:.3f} -> {sum(r['after'] == r['gold'] for r in ps) / n:.3f}  "
              f"gain {sum(r['gain'] for r in ps) / n:+.1%} ({lo:+.1%} to {hi:+.1%})  fixed {sum(r['gain'] == 1 for r in ps)}  "
              f"broken {sum(r['gain'] == -1 for r in ps)}")
    ps = paired(before, after, PRIMARY)
    for name in ("before", "after"):
        print(f"  {name}: errors (label <- expert)", dict(Counter(f"{r[name]} <- {r['gold']}" for r in ps if r[name] != r["gold"]).most_common()))
    print("  gain per round", {p: sum(r["gain"] for r in ps if r["part"] == p) for p in TEST})
    print("  rules named", dict(Counter(r["first"][PRIMARY]["rule"] for r in after).most_common()))
    print("label + reason rule: kept / wrong")
    for name, rs in (("without", before), ("with", after)):
        keep = debate.COMPARED["reason"]
        cells = [(k := debate.kept(rs, keep, t), f"{len(k)}/{sum(map(debate._wrong, k))}")[1] for t in range(5, 11)]
        k, taus = debate.held_out(rs, keep)
        w = sum(map(debate._wrong, k))
        print(f"  {name:8} t=5..10 {cells}  held-out rounds: kept {len(k)} ({len(k) / n:.1%}) wrong {w} miss {w / n:.2%} t {list(taus.values())}")


def main(step, cap_usd):
    {"build": lambda: run_build(cap_usd), "test": lambda: run_test(cap_usd), "report": report,
     "noexpl": lambda: run_noexpl(cap_usd), "noexpl-report": noexpl_report}[step]()
