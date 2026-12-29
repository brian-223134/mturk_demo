"""Lineage, step 0: is there room for a Playbook on the news releases of FakeHealth? (12-29)

Carrying a Playbook between unlike benchmarks showed no gain (sb/cumulate.py, sb/similar.py). In a lab the next project often has the same
experts and the same criteria. FakeHealth can stand for that: HealthNewsReview judged health news stories and news releases by the same
criteria and wrote down why. The comparison itself (stories -> releases) is step 1. Here only: does a Playbook learned from releases raise the
score on releases at all? If not, there is nothing for a carried Playbook to gain and the comparison stops.

Task: does a release meet a criterion (Satisfactory / Not Satisfactory), four criteria: benefits, harms, quality of evidence, alternatives.
Criteria the experts called "Not Applicable" are left out. One request per release with the four questions; the labeler reads the text of the
release and the questions, never the experts' label, reason, names or star rating. The generator reads label and reason, without the names.

Items: the fixed list runs/lineage_design/split.json, checked by its hash. Two builds from an empty Playbook, 20 other releases each, one round
of the usual procedure (sb/screen.py: edit -> relabel -> accept when the learning score rises, else one repair, else no Playbook = gain 0).
Both are measured on the same 80 releases. The releases, stories and measured items of the later steps are not read here.

Fixed before the run:
  score    mean of the shares found of "Satisfactory" and "Not Satisfactory", all four criteria together (most are not satisfactory)
  go on    mean score of the two builds minus no Playbook >= 2 points, otherwise the lineage comparison stops here.
           This only decides about the next step: 80 releases are too few to call a gain of 2 points an effect
Beside it, never part of the decision: the 95% interval (releases redrawn), each build and criterion, and `unrelated` = the rules of a project
about short stories (TTCW, sb/cumulate.py, repeats a and b), which shows what any added rules do.
Some of the criteria need judgment (two reviewers agreed on 74% in a sample of 30 stories), so the experts' label is not a fully objective answer.

  SB_BUDGET_USD=... ./run_debate_env.sh lineage probe [--cap 1]    # paid, 5 learning releases: format and price; the run reuses the answers
  SB_BUDGET_USD=... ./run_debate_env.sh lineage run [--cap 1]      # paid; the cap covers probe + run; writes runs/projects/lineage.json
  ./run_debate_env.sh lineage report
"""
import hashlib
import json
import re
import zipfile
from collections import Counter

from . import debate, ext, llm, screen
from .common import PRIMARY, RUNS, read_jsonl
from .projects import OUT, Calls, Project

TAG = "projects/lineage"
SPLIT, ZIP = RUNS / "lineage_design" / "split.json", ext.RAW / "fakehealth" / "FakeHealth.zip"
SPLIT_SHA = "a952dff683b75803b2d8c4dcbf12476b671ebddd33bbad3d8244fd3c43cb1936"
BUILDS = {"a": 1, "b": 101}                                  # build -> draw, as in sb/screen.py
PROBE, GO_ON = 5, 0.02
LABELS = ["Satisfactory", "Not Satisfactory"]
CRITERIA = {"benefits": (1, "Does the news release adequately quantify the benefits of the treatment/test/product/procedure?"),       # place in the data
            "harms": (2, "Does the news release adequately explain/quantify the harms of the intervention?"),
            "evidence": (3, "Does the news release seem to grasp the quality of the evidence?"),
            "alternatives": (6, "Does the news release compare the new approach with existing alternatives?")}


########## data ##########

def split(path=SPLIT, sha=SPLIT_SHA):
    """-> {"a", "b", "test": ids}. Fails when the list was changed or a release would serve two purposes."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError(f"{path.name} is not the fixed list")
    s = json.loads(raw)
    parts = {**dict(zip(BUILDS, s["precheck_learn"], strict=True)), "test": s["precheck_test"]}
    ids = [i for p in parts.values() for i in p]
    later = set(s["measure"]) | set(s["left_releases"]) | {i for p in s["learn"] for i in p}
    if len(ids) != len(set(ids)) or set(ids) & later:
        raise ValueError("a release serves two purposes")
    return parts


def nameless(text, reviewers):
    """An expert's reason without the names of the reviewers ("Dan Mayer" also when the list says "Daniel Mayer, MD")."""
    for r in reviewers or []:
        name = r.split(",")[0].split()
        if len(name) > 1:
            text = re.sub(rf"\b{re.escape(name[0][0])}[\w.'’-]*\s+(?:[A-Z][\w.'’-]*\s+)?{re.escape(name[-1])}\b", "(name)", text)
    return text


def load(parts, path=ZIP, kind="HealthRelease", criteria=CRITERIA):
    """parts: {name: ids} -> {name: items}, one item per text and applicable criterion. Texts of other releases or stories are not opened."""
    want, out = {i for p in parts.values() for i in p}, {}
    with zipfile.ZipFile(path) as z:
        reviews = {x["news_id"]: x for x in json.loads(z.read(f"FakeHealth/dataset/reviews/{kind}.json")) if x["news_id"] in want}
        texts = {i: json.loads(z.read(f"FakeHealth/dataset/content/{kind}/{i}.json"))["text"].strip() for i in sorted(want)}
    for part, ids in parts.items():
        out[part] = []
        for i in ids:
            for name, (at, question) in criteria.items():
                c = reviews[i]["criteria"][at]
                if c["question"].strip() != question:
                    raise ValueError(f"{i}: another question at place {at}")
                if c["answer"] in LABELS:
                    out[part].append({"id": f"{i}|{name}", "group": i, "gold": c["answer"], "criterion": name, "text": texts[i],
                                      "why": " ".join(nameless(c["explanation"] or "", reviews[i]["reviewers"]).split())})
    return out


class Reviews(Project):
    note, balanced = screen.NOTE, True

    def __init__(self, name="release", noun="news release", criteria=CRITERIA):
        self.name, self.noun, self.criteria = name, noun, criteria
        self.instr = (f"You are given a {noun} about a health treatment, test, product or procedure, and four questions. For each question decide, as an "
                      f"expert reviewer of health news would, whether the {noun} is Satisfactory (it does what the question asks) or Not Satisfactory "
                      "(it does not).\n" + "\n".join(f"- {name}: {question}" for name, (_, question) in criteria.items()))

    def prompt(self, text, rules):
        schema = {name: {"reason": "one short sentence", "label": "|".join(LABELS)} for name in self.criteria}
        return f"# Task instructions\n{self.instr}\n\n{screen._guide(rules)}# {self.noun.capitalize()}\n{text}\n\n# Required output (JSON)\n{json.dumps(schema)}"

    def requests(self, items, rules):
        by = {}
        for i, x in enumerate(items):
            by.setdefault(x["group"], []).append(i)

        def parse(raw, ids):
            try:
                said = llm.parse_json(raw)
                return [screen._match((said.get(items[i]["criterion"]) or {}).get("label"), LABELS) for i in ids]
            except (ValueError, AttributeError):
                return [None] * len(ids)
        return [(self.prompt(items[ids[0]]["text"], rules), ids, lambda raw, ids=ids: parse(raw, ids)) for ids in by.values()]

    def show(self, x, seen):
        """For the generator: the text once, then the experts' reason for each criterion."""
        new = x["group"] not in seen
        name = seen.setdefault(x["group"], f"{self.noun} {len(seen) + 1}")
        return ((f"{name}\n{x['text']}" if new else f"{name} (text as shown before)")
                + f"\n\nquestion to label: {x['criterion']}: {self.criteria[x['criterion']][1]}\nthe experts' own words: {x['why'] or '(none)'}")


def unrelated(build):
    """The final rules of a project about short stories, learned in the same repeat."""
    return json.loads((OUT / "cumulate.json").read_text())["repeats"][build]["alone"]["ttcw"]["rules"]


########## run ##########

class LineageCalls(Calls):
    tag = TAG


def _calls(cap_usd):
    return LineageCalls(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))


def probe(cap_usd):
    """The first requests of build a, one after the other: what an answer looks like and costs."""
    calls, project, log = _calls(cap_usd), Reviews(), []
    items = load({"a": split()["a"][:PROBE]})["a"]
    ask, none = debate.caller(calls.cap, f"{TAG}/{project.name}/a/none", log), 0
    for n, (prompt, _, parse) in enumerate(project.requests(items, [])):
        raw = ask(PRIMARY, "label", [{"role": "user", "content": prompt}])
        none += parse(raw).count(None)
        if not n:
            print(raw)
    mean = lambda k: sum(c[k] or 0 for c in log) / len(log)
    print(f"{len(log)} requests, {len(items)} labels, {none} without a label; mean tokens in {mean('prompt_tokens'):.0f} out {mean('completion_tokens'):.0f} "
          f"reasoning {mean('reasoning_tokens'):.0f}, ${mean('cost'):.5f} each; spent ${calls.cap.used():.4f} of ${cap_usd}")


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    calls, project, data = _calls(cap_usd), Reviews(), load(split())
    test, ids = data["test"], [x["id"] for x in data["test"]]
    result = {"balanced": True, "items": [{k: x[k] for k in ("id", "group", "gold", "criterion")} for x in test], "none": None, "builds": [], "unrelated": []}

    def save(say):
        result["cost"] = calls.cap.used()
        (OUT / "lineage.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        print(f"{say}, spent ${result['cost']:.3f}", flush=True)
    try:
        books = {b: screen.build(project, data[b], lambda ru, step, b=b: calls.label(project, data[b], ru, f"{b}/{step}"), calls.generate(project, b), draw)
                 for b, draw in BUILDS.items()}
        result["none"] = calls.label(project, test, [], "test/none")
        save(f"no Playbook: {result['none'].count(None)} of {len(test)} without a label")
        for b, book in books.items():
            labels = calls.label(project, test, book["rules"], f"test/{b}") if book["rules"] else result["none"]
            result["builds"].append({**book, "test_ids": ids, "labels": labels})
            save(f"build {b}: {book['accepted']}, {len(book['rules'])} rules, learn {book['before']:.3f} -> {book['after']:.3f}")
        for b in BUILDS:
            result["unrelated"].append({"test_ids": ids, "labels": calls.label(project, test, unrelated(b), f"test/unrelated-{b}")})
            save(f"unrelated rules {b}")
    except (debate.CapReached, llm.BudgetExceeded) as e:
        print("stopped:", e)


########## report ##########

def go_on(gain):
    return gain >= GO_ON - 1e-9


def line(name, rows, value):
    n, (lo, hi) = len(rows), debate.interval(rows, value)
    gain = sum(map(value, rows)) / n
    print(f"  {name:32} {gain:+.1%} ({lo:+.1%} to {hi:+.1%})")
    return gain


def found(items, labels, criterion, gold):
    hits = [p == gold for x, p in zip(items, labels) if x["gold"] == gold and criterion in (None, x["criterion"])]
    return f"{sum(hits)}/{len(hits)}"


def report():
    d = json.loads((OUT / "lineage.json").read_text())
    if len(d["builds"]) < len(BUILDS):
        return print("the run is not finished: no decision")
    items, sets = d["items"], {"none": d["none"], **{f"{k} {b}": x["labels"] for k in ("builds", "unrelated") for b, x in zip(BUILDS, d[k])}}
    print(f"{len({x['group'] for x in items})} releases, {len(items)} labels {dict(Counter(x['gold'] for x in items))}")
    print("score; found of the experts' Satisfactory / Not Satisfactory: all, " + ", ".join(CRITERIA))
    for name, labels in sets.items():
        print(f"  {name:12} {screen.score(items, labels, True):.3f}  " + "  ".join(" ".join(found(items, labels, c, g) for g in LABELS) for c in (None, *CRITERIA))
              + f"  no label {labels.count(None)}")
    rows = screen.rows_of(d)
    print("gain over no Playbook, 95% interval")
    gain = line("Playbook, mean of the builds", rows, lambda r: r["gain"])
    for b, x in zip(BUILDS, d["builds"]):
        line(f"build {b}", screen.rows_of({**d, "builds": [x]}), lambda r: r["gain"])
    if len(d["unrelated"]) == len(BUILDS):
        other = {r["id"]: r["gain"] for r in screen.rows_of({**d, "builds": d["unrelated"]})}
        line("unrelated rules (reference)", rows, lambda r: other[r["id"]])
        line("Playbook - unrelated (reference)", rows, lambda r: r["gain"] - other[r["id"]])
    print(f"-> {'go on to step 1' if go_on(gain) else 'stop the lineage comparison here'} (needs {GO_ON:+.0%} or more; not a test of an effect)")
    for b, x in zip(BUILDS, d["builds"]):
        print(f"-- build {b}: {x['accepted']}, learn {x['before']:.3f} -> {x['after']:.3f}, tried {[round(t['score'], 3) for t in x['tries']]}")
        print("\n".join(f"  [{r['rid']}] {r['text']}" for r in x["rules"]) or "  (no Playbook)")
    print(f"cost ${d['cost']:.4f}")


def main(step, cap_usd):
    {"probe": lambda: probe(cap_usd), "run": lambda: run(cap_usd), "report": report}[step]()
