"""External multi-annotator datasets (12-02): the three-model, two-turn 1-10 confidence pipeline on public data
with every annotator's labels, scored with the miss-rate criterion (suggested in the 12-02 review).

Datasets (raw files in ext_data/raw, never committed; see research_notes/다중 평가자 라벨링 데이터셋):
  frank      FRANK: summary sentence vs news article, 3 annotators, Factual / Not factual (binary)
  lfqa       LFQA-Verification: answer sentence vs evidence docs, 3 annotators, Supported / Partially / Not
             (nominal 3-class; 'Partially' is its own category, user decision (6))
  summeval   SummEval: summary vs article, 4 dimensions 1-5, 3 experts + 5 crowd workers (monotonic)
  helpsteer2 HelpSteer2 disagreements: response vs prompt, 5 attributes 0-4, 2-6 annotators (monotonic);
             a 3,000-row sample (user decision (9))

Gold variants (user decisions 12-01): ordinal -> majority as more-than-half or plurality, then median, and a
.5 median rounded down or up; nominal -> majority, and a no-majority item counted strict (AI wrong), lenient
(AI right if its label is one of the tied labels) or excluded. SummEval gold from the 3 experts or all 8 raters.
The 1% target is pooled per dataset (decision 7). Turn 1 is the labeling prompt without a Skillbook (none exists
for these tasks yet); weak-spot notes come from the primary labeler's train mistakes, then turn 2 asks the 1-10 rubric.

  PYTHONPATH=. .venv/bin/python -m sb.ext prep
  ./run_ext_env.sh label  --split train|test      # three models
  ./run_ext_env.sh notes                          # one generator call per dataset, frozen afterwards
  ./run_ext_env.sh conf   --split train|test
  PYTHONPATH=. .venv/bin/python -m sb.ext analyze # no API calls -> runs/ext/analysis.json
"""
import ast
import gzip
import hashlib
import json
import random
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import exp
from pathlib import Path

from . import llm, multi, multi10
from .common import GENERATOR, LABELERS, PRIMARY, ROOT, RUNS, read_jsonl, write_jsonl

RAW = ROOT / "ext_data" / "raw"
UNITS = ROOT / "ext_data" / "units"
OUT = RUNS / "ext"
DATASETS = ["frank", "lfqa", "summeval", "helpsteer2"]
SETTINGS = LABELERS
KEYS = list(LABELERS)
HS2_SAMPLE = 3000
SEED = 1202

########## task text ##########

INSTR = {
    "frank": """Your task is to check whether each sentence of a machine-written summary is factually consistent with the news article it summarizes.
 - Factual: everything the sentence states is supported by the article.
 - Not factual: the sentence contains at least one factual error. Error types:
   - Predicate error: the relation or action stated between entities or events is wrong.
   - Entity error: the subject or object of a statement is the wrong entity.
   - Circumstance error: the time, place or manner of an event is wrong.
   - Coreference error: a pronoun or reference points to the wrong entity or to none.
   - Discourse link error: statements are linked wrongly, for example a wrong cause or a wrong order of events.
   - Out-of-article error: the sentence states information that cannot be verified from the article.
   - Grammatical error: the sentence is so ungrammatical that its meaning is wrong or unclear.
 - Judge each sentence against the article only. Earlier sentences of the summary may be used to resolve references.""",
    "lfqa": """Your task is to judge whether each sentence of an answer to a question is supported by the evidence documents.
 - Supported: the evidence documents fully support everything the sentence states.
 - Partially supported: some of what the sentence states is supported by the documents, but not all of it.
 - Not supported: the documents do not support the sentence, or contradict it.
 - Judge each sentence against the evidence documents only, not against your own knowledge.""",
    "summeval": """Your task is to rate a machine-written summary of a news article on four dimensions, each on a 1-5 scale (1 = worst, 5 = best).
 - Coherence: the collective quality of all sentences. The summary should be well-structured and well-organized; it should not be a heap of related information, but build from sentence to sentence into a coherent body of information about a topic.
 - Consistency: the factual alignment between the summary and the article. A factually consistent summary contains only statements that are entailed by the article. Penalize summaries that contain hallucinated facts.
 - Fluency: the quality of individual sentences. Sentences should have no repetition, formatting problems, capitalization errors or obviously ungrammatical text that makes them hard to read.
 - Relevance: the selection of important content from the article. The summary should include only important information. Penalize redundancies and excess information.""",
    "helpsteer2": """Your task is to rate an assistant's response to a user's prompt on five attributes, each on a 0-4 scale (0 = lowest, 4 = highest).
 - Helpfulness: overall helpfulness of the response to the prompt.
 - Correctness: inclusion of all pertinent facts without errors.
 - Coherence: consistency and clarity of expression.
 - Complexity: intellectual depth required to write the response (whether it could be written by anyone with basic language competency or requires deep domain expertise).
 - Verbosity: amount of detail included in the response, relative to what is asked for in the prompt.
 - The prompt may be a conversation; rate only the final assistant response.""",
}
DIMS = {"summeval": ["coherence", "consistency", "fluency", "relevance"],
        "helpsteer2": ["helpfulness", "correctness", "coherence", "complexity", "verbosity"]}
SCALE = {"summeval": (1, 5), "helpsteer2": (0, 4)}
CLASSES = {"frank": ["Factual", "Not factual"], "lfqa": ["Supported", "Partially supported", "Not supported"]}
KIND = {"frank": "binary", "lfqa": "nominal", "summeval": "ordinal", "helpsteer2": "ordinal"}


def group_split(group):
    """20% train / 80% test by a hash of the group (article or question), as in the handoff data."""
    return "train" if int(hashlib.md5(group.encode()).hexdigest(), 16) % 5 == 0 else "test"


########## prep: raw files -> calls ##########

def _frank():
    out = []
    for x in json.load(open(RAW / "frank" / "human_annotations_sentence.json")):
        sents, anns = x["summary_sentences"], x["summary_sentences_annotations"]
        units = []
        for i, (s, a) in enumerate(zip(sents, anns)):
            votes = ["Factual" if set(v) <= {"NoE"} else "Not factual" for v in (a[f"annotator_{k}"] for k in range(3))]
            units.append({"key": f"S{i + 1}", "text": s, "ratings": votes})
        item = (f"## Article\n{x['article']}\n\n## Summary sentences\n" + "\n".join(f"- [{u['key']}] {u['text']}" for u in units))
        out.append({"id": f"frank|{x['hash']}|{x['model_name']}", "group": x["article"][:300], "item": item,
                    "doc": x["article"], "units": units})
    return out


def _lfqa():
    docs = {q["question_id"]: q for q in json.load(open(RAW / "lfqa" / "docs-webgpt.json"))}
    out = []
    norm = {"supported": "Supported", "partially": "Partially supported", "not_supported": "Not supported"}
    for f in sorted((RAW / "lfqa").glob("annotations-*.json")):
        setting = f.stem.replace("annotations-", "")
        for x in json.load(open(f)):
            d = docs[x["question_id"]]
            doc = "\n\n".join(f"[Doc {i + 1}] {e['title']}\n{e['text']}" for i, e in enumerate(d["docs"]))
            units = [{"key": f"S{i + 1}", "text": a["answer"].replace("</s>", "").strip(), "ratings": [norm[l] for l in a["labels"]]}
                     for i, a in enumerate(x["annotations"])]
            item = (f"## Question\n{x['question']}\n\n## Evidence documents\n{doc}\n\n## Answer sentences\n"
                    + "\n".join(f"- [{u['key']}] {u['text']}" for u in units))
            out.append({"id": f"lfqa|{setting}|{x['question_id']}", "group": f"q{x['question_id']}", "item": item,
                        "doc": "\n\n".join(e["text"] for e in d["docs"]), "units": units})
    return out


def _summeval():
    text = {r["id"]: r["text"] for r in json.load(open(RAW / "summeval" / "mteb_text.json"))}
    out = []
    for l in open(RAW / "summeval" / "model_annotations.aligned.jsonl"):
        x = json.loads(l)
        ex, tu = x["expert_annotations"], x["turker_annotations"]
        units = [{"key": d, "ratings": [a[d] for a in ex], "ratings_all": [a[d] for a in ex + tu]} for d in DIMS["summeval"]]
        item = f"## Article\n{text[x['id']]}\n\n## Summary\n{x['decoded']}"
        out.append({"id": f"summeval|{x['id']}|{x['model_id']}", "group": x["id"], "item": item, "units": units})
    return out


def _hs2_turns(prompt):
    parts = re.split(r"\n?<extra_id_1>(User|Assistant)\n", prompt)
    if len(parts) == 1:
        return f"## Prompt\n{prompt}"
    lines = [f"User: {parts[0]}"] + [f"{parts[i]}: {parts[i + 1]}" for i in range(1, len(parts) - 1, 2)]
    return "## Conversation\n" + "\n\n".join(lines)


def _helpsteer2():
    rows = [json.loads(l) for l in gzip.open(RAW / "helpsteer2" / "disagreements.jsonl.gz")]
    idx = sorted(random.Random(SEED).sample(range(len(rows)), HS2_SAMPLE))
    out = []
    for i in idx:
        x = rows[i]
        units = [{"key": d, "ratings": list(x[d])} for d in DIMS["helpsteer2"]]
        item = f"{_hs2_turns(x['prompt'])}\n\n## Response to rate\n{x['response']}"
        out.append({"id": f"helpsteer2|{i}", "group": x["prompt"], "item": item, "units": units})
    return out


def _mteb_text():
    """SummEval's aligned file has no article text; the 100 source articles come from the mteb copy (same ids)."""
    p = RAW / "summeval" / "mteb_text.json"
    if p.exists():
        return
    import urllib.request
    url = "https://datasets-server.huggingface.co/rows?dataset=mteb/summeval&config=default&split=test&offset=0&length=100"
    rows = json.load(urllib.request.urlopen(url, timeout=60))["rows"]
    p.write_text(json.dumps([{"id": r["row"]["id"], "text": r["row"]["text"]} for r in rows]))


def prep():
    _mteb_text()
    UNITS.mkdir(parents=True, exist_ok=True)
    for ds, f in (("frank", _frank), ("lfqa", _lfqa), ("summeval", _summeval), ("helpsteer2", _helpsteer2)):
        calls = f()
        for c in calls:
            c["split"] = group_split(c["group"])
        write_jsonl(UNITS / f"{ds}.jsonl", calls)
        n = Counter(c["split"] for c in calls)
        print(f"{ds}: {len(calls)} calls, {sum(len(c['units']) for c in calls)} units, train {n['train']} / test {n['test']}")


def calls(ds, split):
    return [c for c in read_jsonl(UNITS / f"{ds}.jsonl") if c["split"] == split]


########## turn 1 ##########

def schema(ds, call):
    if ds in CLASSES:
        opts = " or ".join(CLASSES[ds])
        return {u["key"]: opts for u in call["units"]}
    lo, hi = SCALE[ds]
    return {d: f"integer {lo}-{hi}" for d in DIMS[ds]}


COND = ""          # "" = no Skillbook (first pass), "S" = with the dataset's markdown Skillbook (sb/ext_book.py)
BOOKS = OUT / "skillbook"


def book(ds):
    """Final markdown Skillbook rules of a dataset (written by sb/ext_book.py)."""
    from .render import GUIDE_HEAD
    text = (BOOKS / f"{ds}.md").read_text(encoding="utf-8").rstrip("\n")
    head, _, body = text.partition("\n\n")
    assert head == GUIDE_HEAD, f"{ds}: unexpected guide head"
    return [ln[2:] for ln in body.split("\n") if ln.startswith("- ")]


def rules_now(ds):
    return book(ds) if COND == "S" else None


def prompt1(ds, call, rules=None):
    """The labeling prompt; rules (a list, possibly empty) adds the "# Annotation guide" section as in the handoff."""
    from .render import GUIDE_HEAD
    parts = ["# Task instructions\n" + INSTR[ds]]
    if rules is not None:
        parts.append("# Annotation guide\n" + GUIDE_HEAD + ("\n\n" + "\n".join(f"- {r}" for r in rules) if rules else ""))
    parts += ["# Item\n" + call["item"], "# Required output (JSON)\n" + json.dumps(schema(ds, call), ensure_ascii=False)]
    return "\n\n".join(parts)


def _norm_class(ds, v):
    s = re.sub(r"[^a-z]", "", str(v).lower())
    for o in CLASSES[ds]:
        if s == re.sub(r"[^a-z]", "", o.lower()):
            return o
    if ds == "lfqa" and s.startswith("partial"):
        return "Partially supported"
    return None


def parse1(ds, call, raw):
    """-> list of predicted labels aligned with call['units'] (None where missing)."""
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except ValueError:
        return [None] * len(call["units"])
    if not isinstance(obj, dict):
        return [None] * len(call["units"])
    obj = {re.sub(r"\s+", "", str(k)).lower(): v for k, v in obj.items()}
    out = []
    for u in call["units"]:
        v = obj.get(u["key"].lower())
        if ds in CLASSES:
            out.append(None if v is None else _norm_class(ds, v))
        else:
            lo, hi = SCALE[ds]
            try:
                g = int(round(float(v)))
                out.append(g if lo <= g <= hi else None)
            except (TypeError, ValueError):
                out.append(None)
    return out


def value_lp(call, content, logprobs):
    """Probability of each unit's value tokens: the tokens overlapping the value after '"key":' in the output."""
    if not logprobs:
        return [None] * len(call["units"])
    toks = [t.get("token", "") for t in logprobs]
    text = "".join(toks)
    if not text.startswith(content):              # some providers append an end-of-sentence token
        return [None] * len(call["units"])
    starts, pos = [], 0
    for t in toks:
        starts.append(pos); pos += len(t)
    out = []
    for u in call["units"]:
        m = re.search(r'"' + re.escape(u["key"]) + r'"\s*:\s*"?([^",}\n]+)', content, re.I)
        if not m:
            out.append(None); continue
        a, b = m.span(1)
        lp = sum(float(t["logprob"]) for t, s in zip(logprobs, starts) if s < b and s + len(t.get("token", "")) > a)
        out.append(exp(lp))
    return out


def _run(ds, split, key, name, make_msgs, workers=24):
    settings = SETTINGS[key]
    tag = f"ext/{name}/{ds}/{split}"

    def one(c):
        msgs = make_msgs(c)
        if msgs is None:
            return {"id": c["id"], "raw": "", "error": "no turn-1 label"}
        try:
            with multi.confx.POOL:
                content, meta = llm.chat(msgs, settings, tag)
        except llm.BudgetExceeded:
            raise
        except llm.LLMError as e:
            return {"id": c["id"], "raw": "", "error": str(e)[:200]}
        return {"id": c["id"], "raw": content, "error": None, "logprobs": meta.get("logprobs")}

    cs = calls(ds, split)
    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, cs))
    write_jsonl(OUT / name / f"{ds}_{split}.jsonl", res)
    print(f"{name} {ds} {split}: {len(res)} calls, {sum(1 for r in res if r['error'])} errors, "
          f"spent ${llm.total_spent():.2f}", flush=True)
    return res


def label(ds, split, key):
    rules = rules_now(ds)
    return _run(ds, split, key, f"L{COND}_{key}", lambda c: [{"role": "user", "content": prompt1(ds, c, rules)}])


########## weak-spot notes (frozen once written) ##########

NOTES_PROMPT = """You are helping an AI annotator judge how reliable its own labels are.

The annotator labels items for the task below, using the task instructions (shown). We compared its labels on a training set with the labels of several human annotators.

Write the "known weak spots" for this task: 3 to 6 short statements. Each statement describes a kind of item where the annotator's label often differs from the human label, or where the label is fragile. Requirements:
- Each statement must be checkable from the item alone, without knowing the human label.
- Describe the situation in general terms. Do not quote or paraphrase specific items, names, products or numbers.
- Do not say which label is correct and do not tell the annotator how to change its label. A weak spot only says that the label in that situation is uncertain.
- Base every statement on the evidence below. Prefer patterns that recur across several examples over single cases.

# Task instructions
{instructions}

# Evidence

## Overall agreement with the human majority
{overall}

## Labels different from the human annotators
{wrong}

# Output (JSON)
{{"weak_spots": ["statement", "..."]}}"""


def notes_path(ds):
    return OUT / f"notes{COND}" / f"{ds}.json"


def notes(ds, max_examples=40, cut=2500):
    p = notes_path(ds)
    if p.exists():
        return json.loads(p.read_text())["weak_spots"]
    rows = {r["id"]: r for r in read_jsonl(OUT / f"L{COND}_{PRIMARY}" / f"{ds}_train.jsonl")}
    cs = calls(ds, "train")
    n = ok = 0
    wrong = []
    for c in cs:
        preds = parse1(ds, c, rows[c["id"]]["raw"])
        for u, pr in zip(c["units"], preds):
            g = gold_main(ds, u)
            if g is None or pr is None:
                continue
            n += 1; ok += pr == g
            if pr != g:
                wrong.append((c, u, pr))
    random.Random(SEED).shuffle(wrong)
    blocks = []
    for i, (c, u, pr) in enumerate(wrong[:max_examples]):
        item = c["item"] if len(c["item"]) <= cut else c["item"][:cut] + " ..."
        unit = f"{u['key']}" + (f" ({u['text'][:200]})" if "text" in u else "")
        blocks.append(f"### Example {i + 1}\n{item}\n\nUnit: {unit}\nAnnotator: {pr}; humans: {u['ratings']}")
    p_text = NOTES_PROMPT.format(instructions=INSTR[ds], overall=f"{ok} of {n} labels match ({ok / n:.1%}).",
                                 wrong="\n\n".join(blocks))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.with_suffix(".prompt.txt").write_text(p_text, encoding="utf-8")
    content, _ = llm.chat([{"role": "user", "content": p_text}], GENERATOR, f"ext/notes/{ds}")
    ws = [str(w).strip() for w in llm.parse_json(content).get("weak_spots", []) if str(w).strip()]
    if not 3 <= len(ws) <= 6:
        raise SystemExit(f"{ds}: {len(ws)} weak spots")
    p.write_text(json.dumps({"weak_spots": ws}, indent=1, ensure_ascii=False))
    return ws


########## turn 2 ##########

def prompt2(ds, call, preds):
    ws = json.loads(notes_path(ds).read_text())["weak_spots"]
    parts = ["# Confidence\n" + multi10.RUBRIC10 + "\n\nKnown weak spots for this task, found by checking earlier labels "
             "against human annotators:\n" + "\n".join(f"- {w}" for w in ws)]
    if ds in CLASSES:
        parts.append("# Your decisions\n" + "\n".join(f"- [{u['key']}] {p}" for u, p in zip(call["units"], preds)))
        sch = {"confidence": "object mapping every sentence name (S1, S2, ...) to integer 1-10: your confidence in the decision listed for it"}
    else:
        sch = {f"{d}_confidence": "integer 1-10" for d in DIMS[ds]}
    parts.append("# Required output (JSON)\n" + json.dumps(sch, ensure_ascii=False))
    return "\n\n".join(parts)


def conf(ds, split, key):
    lab = {r["id"]: r for r in read_jsonl(OUT / f"L{COND}_{key}" / f"{ds}_{split}.jsonl")}
    rules = rules_now(ds)

    def msgs(c):
        r = lab.get(c["id"])
        if not r or not r["raw"]:
            return None
        preds = parse1(ds, c, r["raw"])
        return [{"role": "user", "content": prompt1(ds, c, rules)}, {"role": "assistant", "content": r["raw"]},
                {"role": "user", "content": prompt2(ds, c, preds)}]
    return _run(ds, split, key, f"C{COND}_{key}", msgs)


def parse2(ds, call, raw):
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except ValueError:
        obj = {}
    if ds in CLASSES:
        m = obj.get("confidence") if isinstance(obj, dict) else None
        m = {str(k).strip().strip("[]").lower(): v for k, v in m.items()} if isinstance(m, dict) else {}
        out = [multi10._g(m.get(u["key"].lower())) for u in call["units"]]
        return [v if v is not None else multi10._g(multi10._loose(raw, u["key"])) for v, u in zip(out, call["units"])]
    out = [multi10._g(obj.get(f"{d}_confidence")) if isinstance(obj, dict) else None for d in DIMS[ds]]
    return [v if v is not None else multi10._g(multi10._loose(raw, f"{d}_confidence")) for v, d in zip(out, DIMS[ds])]


########## gold variants ##########

def ord_gold(ratings, maj="half", rnd="floor"):
    """Ordinal (monotonic) gold: majority ('half' = more than half, 'plural' = a unique most common value),
    otherwise the median; a .5 median is rounded down ('floor') or up ('ceil')."""
    r = [x for x in ratings if x is not None]
    if not r:
        return None
    cnt = Counter(r).most_common()
    v, c = cnt[0]
    if (maj == "half" and c * 2 > len(r)) or (maj == "plural" and (len(cnt) == 1 or c > cnt[1][1])):
        return v
    s = sorted(r)
    m = len(s) // 2
    if len(s) % 2:
        return s[m]
    a, b = s[m - 1], s[m]
    if (a + b) % 2 == 0:
        return (a + b) // 2
    return (a + b) // 2 if rnd == "floor" else (a + b) // 2 + 1      # a .5 median rounded down or up


def nom_gold(ratings):
    """Nominal gold: (label, tied set). label None when no label has more than half the votes."""
    cnt = Counter(ratings).most_common()
    if cnt[0][1] * 2 > len(ratings):
        return cnt[0][0], None
    top = cnt[0][1]
    return None, sorted(k for k, c in cnt if c == top)


ORD_VARIANTS = [("half", "floor"), ("half", "ceil"), ("plural", "floor"), ("plural", "ceil")]


def gold_variants(ds):
    """name -> function(unit) -> gold or a dict {'tie': [...]} for nominal no-majority items."""
    if KIND[ds] == "ordinal":
        v = {f"{m}|{r}": (lambda u, m=m, r=r: ord_gold(u["ratings"], m, r)) for m, r in ORD_VARIANTS}
        if ds == "summeval":
            v.update({f"all8|{m}|{r}": (lambda u, m=m, r=r: ord_gold(u["ratings_all"], m, r)) for m, r in ORD_VARIANTS})
        return v
    return {"majority": lambda u: (lambda g: g[0] if g[0] is not None else {"tie": g[1]})(nom_gold(u["ratings"]))}


def gold_main(ds, u):
    g = list(gold_variants(ds).values())[0](u)
    return None if isinstance(g, dict) else g


########## analysis (no API calls) ##########

def rows(ds, split):
    """One row per scoring unit: preds, lps, g10 for the three models, the unit (for gold variants) and checker score."""
    cs = calls(ds, split)
    lab = {k: {r["id"]: r for r in read_jsonl(OUT / f"L{COND}_{k}" / f"{ds}_{split}.jsonl")} for k in KEYS}
    cf = {k: {r["id"]: r for r in read_jsonl(OUT / f"C{COND}_{k}" / f"{ds}_{split}.jsonl")} for k in KEYS}
    mc = {}
    mp = OUT / "checker" / f"scores_{ds}_{split}.jsonl"
    if mp.exists():
        mc = {tuple(r["uid"]): r["p"] for r in read_jsonl(mp)}
    out = []
    for c in cs:
        per = {}
        for k in KEYS:
            r = lab[k].get(c["id"]) or {}
            raw = r.get("raw") or ""
            per[k] = (parse1(ds, c, raw), value_lp(c, raw, r.get("logprobs")) if raw else [None] * len(c["units"]),
                      parse2(ds, c, (cf[k].get(c["id"]) or {}).get("raw") or ""))
        for i, u in enumerate(c["units"]):
            out.append({"uid": (c["id"], i), "unit": u, "dim": u["key"] if ds in DIMS else "sentence",
                        "preds": [per[k][0][i] for k in KEYS], "lps": [per[k][1][i] for k in KEYS],
                        "g10": [per[k][2][i] for k in KEYS], "g5": None, "mc": mc.get((c["id"], i)), "task": ds})
    return out


def with_gold(rs, ds, variant, tie="strict"):
    """Attach 'gold' for one variant. Nominal ties: strict -> gold is a value no AI label can equal;
    lenient -> the AI label if it is among the tied labels; exclude -> the row is dropped."""
    f = gold_variants(ds)[variant]
    out = []
    for r in rs:
        g = f(r["unit"])
        if isinstance(g, dict):
            if tie == "exclude":
                continue
            g = r["preds"][0] if (tie == "lenient" and r["preds"][0] in g["tie"]) else "__tie__"
        if g is None:
            continue
        out.append({**r, "gold": g})
    return out


def mc_ok(ds, r, cut):
    """The checker agrees with the AI label (FRANK, LFQA only): positive label <-> P(supported) >= cut."""
    if r["mc"] is None:
        return False
    pos = {"frank": "Factual", "lfqa": "Supported"}[ds]
    return (r["mc"] >= cut) == (r["preds"][0] == pos)


def methods(ds):
    from . import e1, select_miss
    m = {k: v for k, v in select_miss.methods(False).items() if k != "p_g5_ge"}
    if ds in ("frank", "lfqa"):
        base = e1.RULES["unan_sum_ge"][1]
        for cut in (0.5, 0.98):
            m[f"unan_sum_ge_mc{cut}"] = (f"만장일치 + 등급 합 ≥ τ + 검증 모델 동의 (cut {cut})", range(3, 31),
                                         lambda r, t, cut=cut, base=base: base(r, t) and mc_ok(ds, r, cut))
    return m


GATE_MIN_KEPT = 30


def gate_method(train_rows, base_key="unan_sum_ge", min_kept=GATE_MIN_KEPT, target=0.01):
    """Opens a (dimension, AI label) group only when, on train at that tau, the base rule keeps >= min_kept of it
    with leak < 1%. The groups are chosen on train rows that already carry the gold of the variant being scored."""
    from . import e1
    grid, base = e1.RULES[base_key]
    opened = {}
    for tau in grid:
        grp = {}
        for r in train_rows:
            if base(r, tau):
                g = grp.setdefault((r["dim"], json.dumps(r["preds"][0])), [0, 0])
                g[0] += 1; g[1] += r["preds"][0] != r["gold"]
        opened[tau] = {k for k, (n, e) in grp.items() if n >= min_kept and e / n < target}
    keep = lambda r, t: base(r, t) and (r["dim"], json.dumps(r["preds"][0])) in opened[t]
    return ("만장일치 + 등급 합 ≥ τ + train에서 고른 (차원, 라벨) 조합만", grid, keep), opened


def analyze_one(ds, variant, tie="strict", data=None):
    """Pooled over the dataset's dimensions (decision 7): per method the lowest tau with train miss < 1%,
    then the method with the lowest train leak."""
    from . import e1, select_miss as S
    data = data or {s: rows(ds, s) for s in ("train", "test")}
    d = {s: {ds: with_gold(rs, ds, variant, tie)} for s, rs in data.items()}
    ms = methods(ds)
    ms["gate"], opened = gate_method(d["train"][ds])
    res = S.evaluate(d, ms, "task")
    if res["gate"]["tau"] is not None:
        res["gate"]["opened"] = sorted(f"{a}={json.loads(b)}" for a, b in opened[res["gate"]["tau"]])
    for k, v in res.items():
        if v["tau"] is None:
            continue
        # per-dimension breakdown on test at the chosen tau
        grid, keep = ms[k][1], ms[k][2]
        v["test_by_dim"] = {}
        for dim in sorted({r["dim"] for r in d["test"][ds]}):
            sub = [r for r in d["test"][ds] if r["dim"] == dim]
            v["test_by_dim"][dim] = e1.cells(sub, lambda r: keep(r, v["tau"]))
    n = {s: len(d[s][ds]) for s in d}
    acc = {s: sum(r["preds"][0] == r["gold"] for r in d[s][ds]) / max(n[s], 1) for s in d}
    return {"variant": variant, "tie": tie, "n": n, "p_acc": acc, "methods": res, "picked": S.pick(res)}


def human_loo(ds, data):
    """alt-test style: on units where the other raters have a strict majority, how often a left-out rater and the
    AI (primary labeler) match it. SummEval uses the 3 experts. -> {split: {human, ai, pairs}}"""
    out = {}
    for s, rs in data.items():
        h = a = n = 0
        for r in rs:
            rt = r["unit"]["ratings"]
            for j in range(len(rt)):
                rest = rt[:j] + rt[j + 1:]
                if len(rest) < 2:
                    continue
                v, c = Counter(rest).most_common(1)[0]
                if c * 2 <= len(rest):
                    continue
                n += 1; h += rt[j] == v; a += r["preds"][0] == v
        out[s] = {"human": h / n if n else None, "ai": a / n if n else None, "pairs": n}
    return out


def analyze():
    out = {"_human": {}}
    for ds in DATASETS:
        if not all((OUT / f"C{COND}_{k}" / f"{ds}_{s}.jsonl").exists() for k in KEYS for s in ("train", "test")):
            print(f"{ds}: not complete, skipped"); continue
        data = {s: rows(ds, s) for s in ("train", "test")}
        out["_human"][ds] = human_loo(ds, data)
        out[ds] = []
        for v in gold_variants(ds):
            for tie in (("strict", "lenient", "exclude") if KIND[ds] == "nominal" else ("strict",)):
                out[ds].append(analyze_one(ds, v, tie, data))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"analysis{COND}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    _print(out)
    return out


def _print(out):
    from . import e1
    for ds, h in out.get("_human", {}).items():
        t = h["test"]
        print(f"human vs AI (left-out rater, test) {ds}: human {t['human']:.3f} AI {t['ai']:.3f} pairs {t['pairs']}")
    for ds, lst in out.items():
        if ds.startswith("_"):
            continue
        for a in lst:
            pk = a["picked"]
            head = f"== {ds} gold={a['variant']} tie={a['tie']} n={a['n']} acc test {a['p_acc']['test']:.3f} picked={pk}"
            print(head)
            for k, v in a["methods"].items():
                if v["tau"] is None:
                    print(f"   {v['label']:44} τ=None"); continue
                line = f"   {v['label']:44} τ={v['tau']:>2}"
                for s in ("train", "test"):
                    c = v[s][ds]; n = sum(c.values()); lk = e1.leak(c)
                    line += (f" | {s} miss {c['fk'] / n * 100:.2f}% leak {'-' if lk is None else f'{lk * 100:.1f}%'}"
                             f" send {(c['ts'] + c['fs']) / n * 100:.0f}%")
                print(line)


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="python -m sb.ext")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("prep")
    for c in ("label", "conf"):
        p = sp.add_parser(c); p.add_argument("--split", required=True)
        p.add_argument("--datasets", nargs="*", default=DATASETS); p.add_argument("--models", nargs="*", default=KEYS)
    p = sp.add_parser("notes"); p.add_argument("--datasets", nargs="*", default=DATASETS)
    sp.add_parser("analyze")
    ap.add_argument("--cond", default="", choices=["", "S"], help='"S" = with the Skillbook')
    a = ap.parse_args()
    global COND
    COND = a.cond
    if a.cmd == "prep":
        prep()
    elif a.cmd in ("label", "conf"):
        for ds in a.datasets:
            for k in a.models:
                (label if a.cmd == "label" else conf)(ds, a.split, k)
    elif a.cmd == "notes":
        for ds in a.datasets:
            print(f"== {ds}"); print("\n".join(f"- {w}" for w in notes(ds)))
    else:
        analyze()
    print(f"spent so far (whole runs/): ${llm.total_spent():.2f}")


if __name__ == "__main__":
    main()
