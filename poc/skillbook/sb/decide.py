"""Decision models as a check on the AI's label, on HealthFC (12-24).

A decision model writes no text: it gives a probability for every option in one pass. It reads the claim, the evidence and the
Playbook, never the labelers' answers. Every item is asked twice, with the options in opposite order, and the two are averaged.
p(label) = the probability it gives to the AI's label (the label of the primary labeler).

Fixed before the run: the models (models.local.json "decision"), and the main comparison = the mean p of all of them.
  reason       label + reason agreement of the three labelers, all grades >= t             (the rule chosen on 12-24)
  p            p(label) >= t
  agree+p      the three labelers agree, and p(label) >= t
  reason+p     label + reason agreement, and p(label) >= t
Each threshold is the one that keeps the most labels with miss <= 1% on the other rounds.

  ./run_debate_env.sh decide run [--cap 0.4]     # paid: r1-r5 without a Playbook, r3-r5 with it
  ./run_debate_env.sh decide report
  ./run_debate_env.sh decide confirm [--cap 0.7] # paid, once, after sb.grow: the holdout, with the thresholds of r3-r5

confirm was fixed after the report and before the holdout was scored: "reason" against "reason+p" (mean of the models that
answered). Both thresholds come from r3-r5 with the Playbook of sb/hfc_book.py and are applied unchanged to v0 and to v5 of the
gate arm (two repeats) of sb/grow.py.
"""
import json
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import debate, hfc, llm
from .common import _MODELS, PRIMARY, env, read_jsonl
from .debate import OUT

URL = "https://openrouter.ai/api/v1/decisions"
MODELS = _MODELS.get("decision") or {}
TAG = "hfc/decide"
MAX_CALL_USD = 0.002
SLOTS = defaultdict(lambda: threading.BoundedSemaphore(6))     # open calls per model: some providers allow only a few
CRITERIA = {
    "Supported": "The evidence indicates that the claim is true or probably true.",
    "Not enough information": "The evidence does not allow a verdict, because studies are missing, too weak or contradictory.",
    "Refuted": "The evidence indicates that the claim is false or probably false.",
}


def body(key, x, rules, flip):
    labels = list(CRITERIA)[::-1] if flip else list(CRITERIA)
    state = {"claim": x["claim"], "evidence_sentences": x["evidence"]}
    ask = "What do the evidence sentences say about the claim? Use only the evidence sentences, not your own medical knowledge."
    if rules:
        state = {"annotation_guide": [r["text"] for r in rules], **state}
        ask += " Follow annotation_guide: it describes how the experts decide."
    return {**MODELS[key], "state": state,
            "questions": {"verdict": {"type": "choice", "instructions": ask, "criteria": {k: CRITERIA[k] for k in labels}}}}


def parse(data):
    """-> {label: probability}, summing to 1."""
    p = ((data.get("answers") or {}).get("verdict") or {}).get("probabilities") or {}
    p = {k: float(p.get(k) or 0) for k in CRITERIA}
    total = sum(p.values())
    if total <= 0:
        raise llm.LLMError(f"no probabilities: {str(data)[:200]}")
    return {k: v / total for k, v in p.items()}


def saved(b):
    """The cache sorts keys, so the order of the options has to be part of the name. The first order keeps its old name."""
    order = list(b["questions"]["verdict"]["criteria"])
    return llm.cache_path({"endpoint": "decisions", **b, **({} if order == list(CRITERIA) else {"order": order})})


def ask(b, tag, cap, tries=6):
    return fetch(b, saved(b), tag, cap, parse, tries)


def fetch(b, path, tag, cap, parse, tries=6):
    """One request, or its saved answer. parse(data) raises when the answer is not usable, and then it is not saved."""
    if path.exists():
        return parse(json.loads(path.read_text()))
    for left in range(tries - 1, -1, -1):
        try:
            with SLOTS[tag], cap.hold(MAX_CALL_USD):
                if llm.total_spent() >= llm.BUDGET_USD:
                    raise llm.BudgetExceeded(f"budget ${llm.BUDGET_USD:.2f} reached")
                r = llm.client().post(URL, headers={"Authorization": f"Bearer {env('OPENROUTER_KEY')}"}, json=b)
                if r.status_code != 200:
                    raise llm.LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
                data = r.json()
                u = data.get("usage") or {}
                llm.log_usage(tag, {"usage": {"prompt_tokens": u.get("input_tokens"), "completion_tokens": u.get("output_tokens"),
                                              "cost": u.get("cost"), "reasoning_tokens": None}, "provider": data.get("provider")})
            p = parse(data)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False))
            return p
        except (llm.httpx.HTTPError, llm.LLMError, ValueError) as e:
            if not left or not debate._temporary(e):
                raise llm.LLMError(f"{tag}: {e}") from e
            time.sleep(2 ** (tries - left))


def both_orders(key, x, rules, cap):
    a, b = (ask(body(key, x, rules, flip), f"{TAG}/{key}", cap) for flip in (False, True))
    return {"p": {k: (a[k] + b[k]) / 2 for k in CRITERIA}, "flipped": max(a, key=a.get) != max(b, key=b.get)}


ARMS = {"without": ("rounds.json", "r1 r2 r3 r4 r5"), "with": ("book_test.json", "r3 r4 r5")}


def records(arm):
    d = json.loads((OUT / ARMS[arm][0]).read_text())
    return d["records"], d.get("rules") or []


def run(cap_usd):
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG)))
    items = {x["id"]: x for x in hfc.load()}
    out, errors = {}, {}
    jobs = [(arm, r["id"], key, rules) for arm in ARMS for rs, rules in [records(arm)] for r in rs for key in MODELS]

    def one(j):
        arm, i, key, rules = j
        try:
            return j, both_orders(key, items[i], rules, cap), None
        except llm.LLMError as e:
            return j, None, str(e)[:250]
    with ThreadPoolExecutor(24) as ex:
        for (arm, i, key, _), p, err in ex.map(one, jobs):
            if err:
                errors.setdefault(key, []).append(err)
            else:
                out.setdefault(arm, {}).setdefault(i, {})[key] = p
    (OUT / "decide.json").write_text(json.dumps(out, ensure_ascii=False))
    print({k: (len(v), v[0]) for k, v in errors.items()} or "no errors", f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def p_label(r, name):
    """Probability of the AI's label: one model, or the mean of all."""
    label, ps = r["first"][PRIMARY]["label"], r["decision"]
    keys = [name] if name != "mean" else list(ps)
    return sum(ps[k]["p"][label] for k in keys) / len(keys) if label else 0.0


def auc(rs, score):
    right, wrong = [score(r) for r in rs if not debate._wrong(r)], [score(r) for r in rs if debate._wrong(r)]
    return sum((a > b) + .5 * (a == b) for a in right for b in wrong) / (len(right) * len(wrong))


def pick(rs, allowed, p, limit=debate.MISS_LIMIT):
    """The lowest p that still keeps miss <= limit, i.e. the one that keeps the most. Above 1 when there is none."""
    best, wrong, xs = 1.01, 0, sorted((r for r in rs if allowed(r)), key=p, reverse=True)
    for n, r in enumerate(xs):
        wrong += debate._wrong(r)
        if wrong > limit * len(rs):
            break
        if n + 1 == len(xs) or p(xs[n + 1]) < p(r):
            best = p(r)
    return best


def held_out(rs, allowed, p):
    out = []
    for part in sorted({r["part"] for r in rs}):
        t = pick([r for r in rs if r["part"] != part], allowed, p)
        out += [r for r in rs if r["part"] == part and allowed(r) and p(r) >= t]
    return out


def line(name, kept, n):
    ids, w = {r["id"] for r in kept}, sum(map(debate._wrong, kept))
    return f"  {name:18} kept {len(kept):3} ({len(kept) / n:.1%})  wrong {w}  miss {w / n:.2%}"


def report():
    data = json.loads((OUT / "decide.json").read_text())
    for arm in ARMS:
        rs = [{**r, "decision": data[arm].get(r["id"], {})} for r in records(arm)[0]]
        full = [r for r in rs if len(r["decision"]) == len(MODELS)]
        n = len(full)
        print(f"\n## {arm} Playbook: {n} of {len(rs)} items, AI label accuracy {1 - sum(map(debate._wrong, full)) / n:.3f}")
        for key in MODELS:
            ps = [(r["decision"][key], r["gold"]) for r in full]
            acc = sum(max(d["p"], key=d["p"].get) == g for d, g in ps) / n
            brier = sum(sum((v - (k == g)) ** 2 for k, v in d["p"].items()) for d, g in ps) / n
            print(f"  {key:6} accuracy {acc:.3f}  Brier {brier:.3f}  answer changed with the order {sum(d['flipped'] for d, _ in ps) / n:.1%}  "
                  f"finds AI errors: AUROC {auc(full, lambda r: p_label(r, key)):.3f}")
        grades = lambda r: sum(f["grade"] or 0 for f in r["first"].values()) + 100 * debate._agree(r)
        print(f"  mean of the models: AUROC {auc(full, lambda r: p_label(r, 'mean')):.3f}   agreement + grades: {auc(full, grades):.3f}")
        print(line("reason", debate.held_out(full, debate.COMPARED["reason"])[0], n))
        for name in ("mean", *MODELS):
            p = lambda r: p_label(r, name)
            for rule, ok in (("p", lambda r: True), ("agree+p", debate._agree), ("reason+p", debate._same_reason)):
                print(line(f"{rule} {name}", held_out(full, ok, p), n))
        sure = [r for r in full if debate._same_reason(r) and debate._all_grades(r, 8)]
        for name, xs in (("wrong", [r for r in sure if debate._wrong(r)]), ("right", [r for r in sure if not debate._wrong(r)])):
            v = sorted(p_label(r, "mean") for r in xs)
            print(f"  reason at 8, {name} ({len(v)}): mean p, quartiles {[round(v[int(q * (len(v) - 1))], 2) for q in (0, .25, .5, .75, 1)]}")


def thresholds(rs):
    """-> (grade threshold of the reason rule, p threshold of reason+p), both from the same items."""
    return (debate.pick_threshold(rs, debate.COMPARED["reason"]),
            pick(rs, debate._same_reason, lambda r: p_label(r, "mean")))


def confirm(cap_usd):
    learned = json.loads((OUT / "decide.json").read_text())["with"]
    t, p = thresholds([{**r, "decision": learned[r["id"]]} for r in records("with")[0] if learned.get(r["id"])])
    print(f"thresholds from r3-r5: grades >= {t}, mean p >= {p:.4f}")
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG)))
    grown, items = json.loads((OUT / "grow.json").read_text()), {x["id"]: x for x in hfc.load()}
    books = {"v0": grown["v0"]["rules"], **{f"{k}/v5": vs[-1]["rules"] for k, vs in grown["arms"].items() if k.endswith("/gate")}}
    out = {}
    for book, rules in books.items():
        def one(j):
            try:
                return j, both_orders(j[1], items[j[0]["id"]], rules, cap)
            except llm.LLMError:
                return j, None
        rs = [{**r, "decision": {}} for r in grown["routing"][book]]
        with ThreadPoolExecutor(24) as ex:
            for (r, key), d in ex.map(one, [(r, key) for r in rs for key in MODELS]):
                if d:
                    r["decision"][key] = d
        out[book] = rs
        n, asked = len(rs), [r for r in rs if r["decision"]]
        reason = debate.kept(rs, debate.COMPARED["reason"], t)
        both = [r for r in asked if debate._same_reason(r) and p_label(r, "mean") >= p]
        print(f"## {book}: {n} items, answers per model {({k: sum(k in r['decision'] for r in rs) for k in MODELS})}")
        print(line("reason", reason, n))
        print(line("reason+p mean", both, n))
        (OUT / "decide_holdout.json").write_text(json.dumps({"t": t, "p": p, "records": out}, ensure_ascii=False))
    print(f"cost of all decide steps ${cap.used():.4f} of ${cap_usd}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report, "confirm": lambda: confirm(cap_usd)}[step]()
