"""Does the decision-model check hold on other datasets? FRANK and LFQA, train split (12-24).

The labels and grades of the three labelers are the saved ones, made with each dataset's Playbook. Only the decision models are
called: one request per article or question, one choice question per sentence, and again with the options in opposite order.
The saved labels have no evidence or basis fields, so the rule is label agreement (not label + reason) and p.

Fixed before the run
  models     the first and the last one of "decision" in models.local.json (the others were slow or expensive)
  rule       agree+p: the three labels are the same and mean p(AI label) >= T
  T          one threshold for every dataset, taken from HealthFC r3-r5 with the same rule and models, never from these data
  passes if  on BOTH datasets miss < 1% and it keeps more labels than the rule in use (primary and judge model both at 10)
Secondary: thresholds from four of five folds (whole articles / questions) applied to the fifth, against agreement + grades.
A sentence without an expert majority counts as wrong.

  ./run_debate_env.sh transfer run [--cap 0.3]
  ./run_debate_env.sh transfer report            # no API calls
"""
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import debate, decide, ext, llm
from .common import PRIMARY, read_jsonl
from .debate import OUT

DATASETS = ("frank", "lfqa")
TAG = "hfc/transfer"
MODELS = list(dict.fromkeys(list(decide.MODELS)[:1] + list(decide.MODELS)[-1:]))
LABELER_DIRS = {PRIMARY: PRIMARY, debate.DEBATER: debate.DEBATER,
                debate.JUDGE: next(iter(debate._MODELS.get("candidates") or {}), debate.JUDGE)}     # folder of the saved answers
ASK = {
    "frank": "Is sentence [{key}] of the summary factually consistent with the article? Judge it against the article only. "
             "Earlier sentences of the summary may be used to resolve references.",
    "lfqa": "Is sentence [{key}] of the answer supported by the evidence documents? Judge it against the documents only, not "
            "against your own knowledge.",
}
CRITERIA = {
    "frank": {"Factual": "Everything the sentence states is supported by the article.",
              "Not factual": "The sentence has at least one factual error: a wrong relation or action, entity, time, place, manner, "
                             "reference or link between statements, information that is not in the article, or grammar so broken "
                             "that the meaning is wrong or unclear."},
    "lfqa": {"Supported": "The evidence documents fully support everything the sentence states.",
             "Partially supported": "Some of what the sentence states is supported by the documents, but not all of it.",
             "Not supported": "The documents do not support the sentence, or contradict it."},
}


def body(key, ds, call, rules, flip):
    labels = list(CRITERIA[ds])[::-1] if flip else list(CRITERIA[ds])
    state = {**({"annotation_guide": rules} if rules else {}), "item": call["item"]}
    more = " Follow annotation_guide: it describes how the experts decide." if rules else ""
    return {**decide.MODELS[key], "state": state,
            "questions": {u["key"]: {"type": "choice", "instructions": ASK[ds].format(key=u["key"]) + more,
                                     "criteria": {k: CRITERIA[ds][k] for k in labels}} for u in call["units"]}}


def parse(ds, call):
    def parse(data):
        out = []
        for u in call["units"]:
            p = ((data.get("answers") or {}).get(u["key"]) or {}).get("probabilities") or {}
            p = {k: float(p.get(k) or 0) for k in CRITERIA[ds]}
            if sum(p.values()) <= 0:
                raise llm.LLMError(f"no probabilities for {u['key']}: {str(data)[:200]}")
            out.append({k: v / sum(p.values()) for k, v in p.items()})
        return out
    return parse


def one_call(key, ds, call, rules, cap):
    """-> per sentence {"p": mean of both orders, "flipped": the answer changed}."""
    res = []
    for flip in (False, True):
        b = body(key, ds, call, rules, flip)
        path = llm.cache_path({"endpoint": "decisions", "order": "flipped" if flip else "listed", **b})
        res.append(decide.fetch(b, path, f"{TAG}/{ds}/{key}", cap, parse(ds, call)))
    return [{"p": {k: (a[k] + b[k]) / 2 for k in a}, "flipped": max(a, key=a.get) != max(b, key=b.get)} for a, b in zip(*res)]


def run(cap_usd):
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG)))
    jobs = [(key, ds, c, ext.book(ds)) for ds in DATASETS for c in ext.calls(ds, "train") for key in MODELS]
    out, errors = {}, Counter()

    def one(j):
        try:
            return j, one_call(*j, cap), None
        except llm.LLMError as e:
            return j, None, str(e)[:200]
    with ThreadPoolExecutor(16) as ex:
        for (key, ds, c, _), res, err in ex.map(one, jobs):
            if err:
                errors[f"{key}/{ds}: {err}"] += 1
            else:
                out.setdefault(ds, {}).setdefault(c["id"], {})[key] = res
    (OUT / "transfer.json").write_text(json.dumps(out, ensure_ascii=False))
    print(dict(errors.most_common(3)) or "no errors", f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def fold(group):
    return int(hashlib.sha256(("transfer|" + group).encode()).hexdigest(), 16) % 5


def load(ds):
    """One record per sentence, in the shape of the HealthFC records."""
    data = json.loads((OUT / "transfer.json").read_text())[ds]
    raw = {k: [{r["id"]: r.get("raw") or "" for r in read_jsonl(ext.OUT / f"{kind}S_{d}" / f"{ds}_train.jsonl")} for kind in "LC"]
           for k, d in LABELER_DIRS.items()}
    out = []
    for c in ext.calls(ds, "train"):
        said = {k: (ext.parse1(ds, c, lab.get(c["id"], "")), ext.parse2(ds, c, conf.get(c["id"], ""))) for k, (lab, conf) in raw.items()}
        got = data.get(c["id"]) or {}
        for i, u in enumerate(c["units"]):
            out.append({"id": f"{c['id']}/{i}", "gold": ext.gold_main(ds, u), "group": c["group"], "part": fold(c["group"]),
                        "first": {k: {"label": l[i], "grade": g[i]} for k, (l, g) in said.items()},
                        "decision": {k: v[i] for k, v in got.items()}})
    return out


def common_threshold():
    """T from HealthFC r3-r5 with the Playbook: agree+p with the same models."""
    d = json.loads((OUT / "decide.json").read_text())["with"]
    rs = [{**r, "decision": {k: d[r["id"]][k] for k in MODELS}} for r in decide.records("with")[0] if all(k in d.get(r["id"], {}) for k in MODELS)]
    return decide.pick(rs, debate._agree, lambda r: decide.p_label(r, "mean")), len(rs)


def report():
    T, m = common_threshold()
    print(f"T = {T:.4f} (HealthFC, {m} items, models {MODELS})")
    p = lambda r: decide.p_label(r, "mean")
    grades = lambda r: sum(f["grade"] or 0 for f in r["first"].values())
    now = lambda r: all((r["first"][k]["grade"] or 0) >= 10 for k in (PRIMARY, debate.JUDGE))
    for ds in DATASETS:
        every = load(ds)
        rs = [r for r in every if len(r["decision"]) == len(MODELS)]
        n = len(rs)
        print(f"\n## {ds}: {n} of {len(every)} sentences, AI label accuracy {1 - sum(map(debate._wrong, rs)) / n:.3f}")
        for k in MODELS:
            acc = sum(max(r["decision"][k]["p"], key=r["decision"][k]["p"].get) == r["gold"] for r in rs) / n
            print(f"  {k}: accuracy {acc:.3f}, answer changed with the order {sum(r['decision'][k]['flipped'] for r in rs) / n:.1%}")
        print(f"  finds AI errors, AUROC: p {decide.auc(rs, p):.3f}, agreement + grades {decide.auc(rs, lambda r: grades(r) + 100 * debate._agree(r)):.3f}")
        rules = {"rule in use": [r for r in rs if now(r)], f"agree+p >= T": [r for r in rs if debate._agree(r) and p(r) >= T],
                 "folds: agree+p": decide.held_out(rs, debate._agree, p), "folds: agree+grades": decide.held_out(rs, debate._agree, grades)}
        for name, kept in rules.items():
            ids = {r["id"] for r in kept}
            lo, hi = debate.interval(rs, lambda r: r["id"] in ids and debate._wrong(r))
            print(decide.line(name, kept, n) + f"  ({lo:.2%}-{hi:.2%})")
        xs = sorted((r for r in rs if debate._agree(r)), key=p, reverse=True)
        print("  wrong when keeping 10, 20, 30, 40, 50%, by p:", [sum(map(debate._wrong, xs[:round(q * n)])) for q in (.1, .2, .3, .4, .5)])
        xs = sorted((r for r in rs if debate._agree(r)), key=lambda r: (grades(r), hashlib.sha256(r["id"].encode()).hexdigest()), reverse=True)
        print("                                    by grades:", [sum(map(debate._wrong, xs[:round(q * n)])) for q in (.1, .2, .3, .4, .5)])


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
