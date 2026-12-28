"""How many photos can the AI keep at a miss below 1%, and does the Playbook raise that share? (12-28)

Last of the four steps for Beans, after the pre-check (sb/beans.py) and the growth experiment (sb/beans_grow.py). Photos: the train photos that
neither of the two used, in random order. Two labelers give a label and then grade it from 1 to 10 with the scale used for the text tasks
(only "exact words" became "exact words or marks"). The AI's label is that of the main labeler.

  guide      published descriptions
  earlier    + the rules of a text project (HealthFC, repeat a), which say nothing about leaves: what any added rules do
  book/a, b  + the two Playbooks that the growth experiment ended with

kept = the AI answers without an expert. miss = wrong labels kept / all labels.
  fixed rule  same label and both grades 10
  picked      same label and both grades at least t, t from 7 to 10: for each fold the t that keeps the most on the other FOLDS - 1 folds at
              miss <= 1% (none if no t does). The scale never gives 10 to a label that says something is absent ("healthy"), so the fixed rule
              can hardly keep healthy leaves; this second reading lets the data decide whether 9 is safe
A grade is asked only when it can matter: when the labels agree, and of the main labeler only when the second one gave at least 7.

Fixed before the run, for the fixed rule (mean of the two Playbooks, photos redrawn, 95% interval):
  "the AI keeps more"  = kept share of book minus guide above 0 and the miss of each Playbook below 1%
  "keeps more, but not safely" = above 0 and a miss of 1% or more; "keeps less" = below 0; otherwise "not shown"
Beside it: book minus earlier, the same comparisons for the picked threshold, the upper end of each miss (exact, 95% two-sided), each label.

All conditions are asked about one block of photos before the next block starts, so a run stopped by the cap still compares the same photos.

  SB_BUDGET_USD=... ./run_debate_env.sh beans route [--cap 1]       # paid; writes runs/projects/beans_route.json
  ./run_debate_env.sh beans route-report
"""
import json
import math
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import beans as B, beans_grow as G, cumulate as M, debate, hfc, llm
from .common import read_jsonl
from .projects import OUT

TAG = "projects/beans_route"
BLOCK, FOLDS, LOW, LIMIT = 65, 5, 7, 0.01
MAIN, SECOND = B.LABELERS
GRADE = hfc.grade_prompt().replace("the exact words", "the exact words or marks")
CONDITIONS = ("guide", "earlier", "book/a", "book/b")


def unused(files, used, seed=11):
    """Train photos that no earlier step has seen, mixed. files: {label: [path]}"""
    items = [{"path": p, "gold": c} for c in B.LABELS for p in sorted(set(files[c]) - set(used))]
    random.Random(seed).shuffle(items)
    return [{"id": f"r{i:03}", "fold": i % FOLDS, **x} for i, x in enumerate(items)]


def prepare():
    files = {c: [str(p.relative_to(G.ROOT)) for p in (G.ROOT / "train" / c).glob("*.jpg")] for c in B.LABELS}
    checked = B.choose({c: [p.split("/", 1)[1] for p in files[c]] for c in B.LABELS})
    learned = [x["path"] for rounds in G.prepare()["rounds"].values() for r in rounds for x in r]
    return unused(files, [f"train/{x['path']}" for x in checked] + learned)


def playbooks():
    learned = json.loads((OUT / "beans_grow.json").read_text())["learn"]["book"]
    return {"guide": "", "earlier": G.view(G.earlier("a")), **{f"book/{b}": G.view(learned[b][-1]["book"]) for b in G.BUILDS}}


def label_and_grade(ask, message):
    """ask(labeler, role, messages) -> text. -> {"labels": [main, second], "grades": [main, second]}; a grade that was not needed is None"""
    raw = {k: ask(k, "label", message) for k in (MAIN, SECOND)}
    labels, grades = {k: B.parse(raw[k])["label"] for k in raw}, {MAIN: None, SECOND: None}
    if labels[MAIN] and labels[MAIN] == labels[SECOND]:
        for k in (SECOND, MAIN):
            grades[k] = hfc.parse_grade(ask(k, "grade", message + [{"role": "assistant", "content": raw[k]}, {"role": "user", "content": GRADE}]))
            if (grades[k] or 0) < LOW:
                break
    return {"labels": [labels[MAIN], labels[SECOND]], "grades": [grades[MAIN], grades[SECOND]]}


def run(cap_usd):
    items, books = prepare(), playbooks()
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))
    result = {"items": items, "answers": {c: [] for c in CONDITIONS}}

    def one(job):
        name, x = job
        try:
            return label_and_grade(debate.caller(cap, f"{TAG}/{name}", [], tries=4), B.message((G.ROOT / x["path"]).read_bytes(), True, books[name]))
        except llm.LLMError as e:                            # no answer: an expert gets the photo
            print("  no answer:", x["id"], name, str(e)[:120], flush=True)
            return {"labels": [None, None], "grades": [None, None]}
    try:
        for start in range(0, len(items), BLOCK):
            block = items[start:start + BLOCK]
            with ThreadPoolExecutor(16) as ex:
                got = list(ex.map(one, [(c, x) for c in CONDITIONS for x in block]))
            for i, c in enumerate(CONDITIONS):
                result["answers"][c] += got[i * len(block):(i + 1) * len(block)]
            print(f"{start + len(block)} of {len(items)} photos, spent ${cap.used():.3f}", flush=True)
    except debate.CapReached as e:
        print("stopped:", e)
    result["cost"] = cap.used()
    (OUT / "beans_route.json").write_text(json.dumps(result, ensure_ascii=False))
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def keeps(a, t):
    return bool(a["labels"][0]) and a["labels"][0] == a["labels"][1] and min(g or 0 for g in a["grades"]) >= t


def outcome(items, answers, t):
    """For each photo (kept, kept and wrong). t: one threshold, or one per fold"""
    ks = [keeps(a, t[x["fold"]] if isinstance(t, dict) else t) for x, a in zip(items, answers)]
    return [(k, k and a["labels"][0] != x["gold"]) for k, x, a in zip(ks, items, answers)]


def pick(items, answers):
    """{fold: threshold}, each picked on the other folds; 11 keeps nothing"""
    out = {}
    for f in range(FOLDS):
        rest = [(x, a) for x, a in zip(items, answers) if x["fold"] != f]
        fits = [(sum(k for k, _ in o), t) for t in range(LOW, 11) for o in [outcome(*zip(*rest), t)] if sum(w for _, w in o) <= LIMIT * len(rest)]
        out[f] = max(fits, default=(0, 11))[1]
    return out


def upper(wrong, n):
    """Upper end of the exact 95% interval of a share"""
    lo, hi = wrong / n, 1.0
    for _ in range(50):
        p = (lo + hi) / 2
        tail = sum(math.comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(wrong + 1))
        lo, hi = (p, hi) if tail > .025 else (lo, p)
    return hi


def difference(plus, minus):
    """Kept share of the plus conditions minus the minus conditions (each a list of outcomes), photos redrawn. -> (difference, low, high)"""
    rows = [{"group": i, "d": sum(o[i][0] for o in plus) / len(plus) - sum(o[i][0] for o in minus) / len(minus)} for i in range(len(minus[0]))]
    return sum(r["d"] for r in rows) / len(rows), *M.interval([{"project": "", "repeat": "", "order": "", "rows": rows}])


def verdict(lo, hi, misses):
    if lo > 0:
        return "the AI keeps more" if max(misses) < LIMIT else "keeps more, but not safely"
    return "keeps less" if hi < 0 else "not shown"


def report():
    result = json.loads((OUT / "beans_route.json").read_text())
    got = result["answers"]
    n = min(len(v) for v in got.values())
    items = result["items"][:n]
    print(f"{n} photos {dict(Counter(x['gold'] for x in items))}")
    for c, a in got.items():
        same = [y["labels"][0] == y["labels"][1] and y["labels"][0] is not None for y in a]
        print(f"{c:9} right: main {sum(y['labels'][0] == x['gold'] for x, y in zip(items, a)) / n:.1%}, second "
              f"{sum(y['labels'][1] == x['gold'] for x, y in zip(items, a)) / n:.1%}; same label {sum(same) / n:.1%}, wrong among them "
              f"{sum(s and y['labels'][0] != x['gold'] for s, x, y in zip(same, items, a))}")
        print("   lower grade of the two:", dict(sorted(Counter(min(g or 0 for g in y["grades"]) for y, s in zip(a, same) if s).items(), reverse=True)))
    hit = {c: [(y["labels"][0] == x["gold"], False) for x, y in zip(items, a)] for c, a in got.items()}
    for other in ("guide", "earlier"):
        print("right, main labeler, book - {}: {:+.1%} ({:+.1%} to {:+.1%})".format(other, *difference([hit["book/a"], hit["book/b"]], [hit[other]])))
    for title, rule in (("fixed rule, both 10", lambda c: 10), ("picked on the other folds", lambda c: pick(items, got[c])),
                        *((f"beside: both at least {t}", lambda c, t=t: t) for t in (9, 8, 7))):
        res = {c: outcome(items, got[c], rule(c)) for c in CONDITIONS}
        wrong = {c: sum(w for _, w in o) for c, o in res.items()}
        print("==", title)
        for c, o in res.items():
            print(f"   {c:9} kept {sum(k for k, _ in o):3} ({sum(k for k, _ in o) / n:.1%}), miss {wrong[c]} ({wrong[c] / n:.2%}, up to {upper(wrong[c], n):.1%}); per label "
                  + ", ".join(f"{g} {sum(k for (k, _), x in zip(o, items) if x['gold'] == g)}" for g in B.LABELS)
                  + (f"; thresholds {list(rule(c).values())}" if isinstance(rule(c), dict) else ""))
        books = [res["book/a"], res["book/b"]]
        for other in ("guide", "earlier"):
            d, lo, hi = difference(books, [res[other]])
            print(f"   book - {other}: {d:+.1%} ({lo:+.1%} to {hi:+.1%}) -> {verdict(lo, hi, [wrong[f'book/{b}'] / n for b in G.BUILDS])}")
    print(f"cost ${result['cost']:.4f}")
