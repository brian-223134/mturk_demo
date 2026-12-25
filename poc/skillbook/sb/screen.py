"""Candidate projects for the per-project / cumulative Playbook comparison: is there room for a Playbook? (12-24)

  PubHealth   a claim and a fact-checker's article -> true / false / mixture / unproven
  FaithBench  a passage and a summary -> consistent / questionable / benign / unwanted (the released worst label over annotators)
  TTCW        a short story and 14 yes/no tests of creative writing; label = majority of three experts

Fixed before the run:
  step 1  label without a Playbook. A candidate with a score of .90 or more is dropped: too little to learn, or the answer leaks.
  step 2  two builds for each remaining candidate, one round each: edit -> relabel -> accept when the learning score rises, else
          one repair, else no Playbook (gain 0). This is the procedure of HealthFC, whose accepted Playbook came from round 1.
          PubHealth, FaithBench: same learning and measuring items, another draw of the shown items.
          TTCW (36 stories): two halves by plot, learn on one and measure on the other.
  result  mean gain of the two builds, groups redrawn: "room" = 95% interval above 0; "unclear" = at least 2 points with an
          interval that includes 0; otherwise "no room".
  score   accuracy; for TTCW the mean of the shares found of "Yes" and of "No", because 85% are "No".
The generator reads what the experts wrote; the labeler never does. FaithBench and TTCW are too small to keep all of them
unseen for the main experiment: what is measured here is listed in the output.

PubHealth uses only authors with at least 5 items and 2 different ratings: most "true" items are plain news stories by reporters,
so the kind of text gives the label away. Sentences that name a rating or repeat the explanation are taken out of the article.

  SB_BUDGET_USD=... ./run_debate_env.sh screen run [--cap 1.6]     # paid; runs/projects/screen.json
  ./run_debate_env.sh screen report
"""
import csv
import hashlib
import json
import re
from collections import Counter

from . import debate, ext, llm
from .common import read_jsonl
from .ext_book import _template, apply_edits, fill, numbered, show_skillbook
from .hfc_book import error_summary
from .projects import OUT, Calls, Project, edit_prompt, verdict
from .render import GUIDE_HEAD

TAG = "projects/screen"
RAW = ext.RAW
LEARN, TEST = 200, 300
TOO_GOOD = 0.90
NOTE = ("\n\n(For you only: the experts' own words below an item are not shown to the annotator, so a rule must be usable from the item alone.)")


def _order(text):
    return hashlib.sha256(("screen|" + text).encode()).hexdigest()


def _guide(rules):
    return "# Annotation guide\n" + GUIDE_HEAD + "\n\n" + "\n".join(f"- {r['text']}" for r in rules) + "\n\n" if rules else ""


def _match(value, labels):
    said = str(value).strip().lower()
    return next((l for l in labels if l.lower() == said), None)


class Single(Project):
    """One item per request, answer {"reason", "label"}."""
    note, max_wrong, max_right = NOTE, 30, 20

    def prompt(self, x, rules):
        schema = {"reason": "one short sentence", "label": "|".join(self.labels)}
        return (f"# Task instructions\n{self.instr}\n\n{_guide(rules)}# Item\n{x['body']}\n\n"
                f"# Required output (JSON)\n{json.dumps(schema)}")

    def parse(self, raw):
        try:
            return _match(llm.parse_json(raw).get("label"), self.labels)
        except (ValueError, AttributeError):
            return None

    def requests(self, items, rules):
        return [(self.prompt(x, rules), [i], lambda raw: [self.parse(raw)]) for i, x in enumerate(items)]

    def show(self, x, seen):
        return x["body"] + f"\n\nthe experts' own words: {x['why'] or '(none)'}"

    def builds(self):
        """-> [(learning items, measuring items, draw)]"""
        learn, test = self.split(self.load())
        return [(learn, test, 1), (learn, test, 101)]


def take(items, sizes):
    """Whole groups in hash order, filling each part up to its size."""
    by = {}
    for x in items:
        by.setdefault(x["group"], []).append(x)
    groups, out = sorted(by, key=_order), []
    for n in sizes:
        part = []
        while groups and len(part) < n:
            part += by[groups.pop(0)]
        out.append(part)
    return out


########## PubHealth ##########

RATING = re.compile(r"\b(we rate|our rat(ing|ings)|rated (this|the|that|it)|our ruling|pants on fire|half[- ]true|mostly[- ](true|false)|unproven|mixture|"
                    r"what's (true|false)|is (false|true)\b|(true|false) claim|truth-o-meter|verdict)", re.I)


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])[\"”']*\s+", text) if s.strip()]


def article(main_text, explanation):
    said = {re.sub(r"\W+", "", s).lower() for s in _sentences(explanation)}
    return " ".join(s for s in _sentences(main_text) if not RATING.search(s) and re.sub(r"\W+", "", s).lower() not in said)


class PubHealth(Single):
    max_wrong, max_right = 24, 14
    name, labels = "pubhealth", ["true", "false", "mixture", "unproven"]
    instr = """You are given a claim and the article a fact-checker wrote about it (sentences that name the rating are removed). Decide how the fact-checker rated the claim:
- true: the claim is accurate.
- false: the claim is not accurate.
- mixture: the claim has both accurate and inaccurate parts, or leaves out something important.
- unproven: there is not enough evidence to call the claim true or false."""

    def load(self, path=RAW / "pubhealth" / "train.tsv"):
        csv.field_size_limit(10 ** 9)
        with open(path, encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f, delimiter="\t") if r["label"] in self.labels]
        who, by = lambda r: " ".join((r["fact_checkers"] or "").split()), {}
        for r in rows:
            by.setdefault(who(r), []).append(r["label"])
        rows, out = [r for r in rows if who(r) and len(by[who(r)]) >= 5 and len(set(by[who(r)])) >= 2], []
        for r in rows:
            text = article(r["main_text"], r["explanation"])
            if 80 <= len(text.split()) <= 600:
                claim = " ".join(r["claim"].split())
                out.append({"id": f"pub{r['claim_id']}", "group": claim.lower(), "gold": r["label"], "why": " ".join(r["explanation"].split())[:600],
                            "body": f"## Claim\n{claim}\n\n## Article\n{text}"})
        return out

    def split(self, items):
        return take(items, (LEARN, TEST))

    def show(self, x, seen):
        short = x["body"] if len(x["body"]) <= 1800 else x["body"][:1800] + " ..."
        return super().show({**x, "body": short}, seen)


########## FaithBench ##########

class FaithBench(Single):
    name, labels = "faithbench", ["Consistent", "Questionable", "Benign", "Unwanted"]
    instr = """You are given a passage and a summary of it. Several experts marked every part of the summary that the passage does not support. Give the most severe mark for the summary as a whole:
- Consistent: everything in the summary is supported by the passage.
- Questionable: it is arguable whether something in the summary is a hallucination; people may disagree.
- Benign: the summary adds something that the passage does not state, but it is supported by world knowledge, common sense or logical reasoning.
- Unwanted: the summary contains a clear hallucination that is not benign: it contradicts the passage or adds unsupported information."""

    def load(self, folder=RAW / "faithbench"):
        csv.field_size_limit(10 ** 9)
        key, notes = lambda s, t: re.sub(r"\W+", "", s + t).lower(), {}
        for p in folder.glob("batch_*.json"):
            for x in json.loads(p.read_text(encoding="utf-8")):
                notes[key(x["source"], x["summary"])] = "; ".join(
                    f"\"{a['summary_span']}\" {a['label'][0]}: {(a.get('note') or '').strip()}" for a in x["annotations"] if a["label"])
        with open(folder / "FaithBench.csv", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        return [{"id": f"faith{i}", "group": r["source"], "gold": r["worst-label"], "why": notes.get(key(r["source"], r["summary"]), "")[:800],
                 "summary": r["summary"].strip(),
                 "body": f"## Passage\n{r['source'].strip()}\n\n## Summary\n{r['summary'].strip()}"} for i, r in enumerate(rows)]

    def show(self, x, seen):
        """Ten summaries share a passage: the generator reads it once."""
        new = x["group"] not in seen
        name = seen.setdefault(x["group"], f"passage {len(seen) + 1}")
        body = x["body"] if new else f"({name} as shown before)\n\n## Summary\n{x['summary']}"
        return super().show({**x, "body": f"{name}\n{body}"}, seen)

    def split(self, items):
        return take(items, (LEARN, TEST))


########## TTCW ##########

class TTCW(Project):
    name, note, max_wrong, max_right, balanced = "ttcw", NOTE, 20, 14, True
    MAX_STORIES = 6                                          # stories in one prompt of the generator

    def __init__(self, folder=RAW / "ttcw"):
        read = lambda n: json.loads((folder / n).read_text(encoding="utf-8"))
        self.tests = {t["ttcw_idx"]: t for t in read("tests.json")}
        self.stories = {s["story_id"]: s["content"] for s in read("stories.json") if len(s["content"].split()) > 100}     # texts that are published
        self.ann = read("ann.json")
        about = lambda t: " ".join(re.split(r"Given the story", t["full_prompt"])[0].split())
        self.instr = ("You are given a short story and 14 tests of creative writing. For each test decide whether the story passes it (Yes) or not (No), "
                      "as an expert in creative writing would.\n" + "\n".join(f"- T{k}: {t['question']} {about(t)}" for k, t in sorted(self.tests.items())))

    def load(self):
        by = {}
        for a in self.ann:
            if a["story_id"] in self.stories:
                by.setdefault((a["story_id"], a["ttcw_idx"]), []).append(a)
        out = []
        for (s, t), votes in sorted(by.items()):
            gold = Counter(v["binary_verdict"] for v in votes).most_common(1)[0][0]
            out.append({"id": f"{s}|T{t}", "group": s.split("_")[0], "near": s, "gold": gold, "story": s, "test": t,
                        "why": " / ".join(f"{v['binary_verdict']}: {' '.join(v['explanation'].split())}" for v in votes)})
        return out

    def requests(self, items, rules):
        by = {}
        for i, x in enumerate(items):
            by.setdefault(x["story"], []).append(i)
        schema = {f"T{k}": {"reason": "a few words", "label": "Yes|No"} for k in sorted(self.tests)}

        def parse(raw, ids):
            try:
                said = llm.parse_json(raw)
                return [_match((said.get(f"T{items[i]['test']}") or {}).get("label"), ["Yes", "No"]) for i in ids]
            except (ValueError, AttributeError):
                return [None] * len(ids)
        return [(f"# Task instructions\n{self.instr}\n\n{_guide(rules)}# Story\n{self.stories[s]}\n\n# Required output (JSON)\n{json.dumps(schema)}",
                 ids, lambda raw, ids=ids: parse(raw, ids)) for s, ids in by.items()]

    def show(self, x, seen):
        new = x["story"] not in seen
        name = seen.setdefault(x["story"], f"story {len(seen) + 1}")
        return ((f"{name}\n{self.stories[x['story']]}" if new else f"{name} (text as shown before)")
                + f"\n\ntest to label: T{x['test']} {self.tests[x['test']]['question']}\nthe experts' own words: {x['why']}")

    def shown_from(self, items, preds, draw):
        """The generator reads whole stories, so it gets the items of a few stories only."""
        ids = set(sorted({x["story"] for x in items}, key=lambda s: _order(f"{draw}|{s}"))[:self.MAX_STORIES])
        keep = [i for i, x in enumerate(items) if x["story"] in ids]
        return [items[i] for i in keep], [preds[i] for i in keep]

    def builds(self):
        items = self.load()
        plots = sorted({x["group"] for x in items}, key=_order)
        a = set(plots[:len(plots) // 2])
        x, y = [i for i in items if i["group"] in a], [i for i in items if i["group"] not in a]
        return [(x, y, 1), (y, x, 101)]


########## one build ##########

def weights(items, balanced):
    """Weight of each item in the score; they sum to 1."""
    if not balanced:
        return [1 / len(items)] * len(items)
    n = Counter(x["gold"] for x in items)
    return [1 / (len(n) * n[x["gold"]]) for x in items]


def score(items, preds, balanced=False):
    return sum(w for w, x, p in zip(weights(items, balanced), items, preds) if p == x["gold"])


def revise(project, start, items, label_all, generate, draw, tag=lambda old, new: new, view=lambda rules: rules):
    """One edit of the Playbook `start`, and one repair when it does not help. The Playbook changes only when the learning score rises.
    tag(old rules, new rules) may mark the new rules; view(rules) is what the generator reads."""
    bal, old = getattr(project, "balanced", False), label_all(start, "none")
    before, tries, rules = score(items, old, bal), [], start
    out = {"rules": start, "accepted": None, "before": before, "after": before, "tries": tries}
    if all(p == x["gold"] for p, x in zip(old, items)):
        return out
    some = getattr(project, "shown_from", lambda i, p, d: (i, p))
    shown, shown_old = some(items, old, draw)
    prompt = edit_prompt(project, shown, shown_old, view(start), draw).replace(error_summary(shown, shown_old), error_summary(items, old))
    for step in ("edit", "repair"):
        new_rules, _, notes = apply_edits(rules, generate(prompt, step)["edits"])
        rules = tag(rules, new_rules)
        new = label_all(rules, step)
        tries.append({"step": step, "score": score(items, new, bal), "n_rules": len(rules), "notes": notes, "rules": rules})
        if tries[-1]["score"] > before:
            return {**out, "rules": rules, "accepted": step, "after": tries[-1]["score"]}
        if step == "edit":
            now = {x["id"]: p for x, p in zip(items, new)}
            seen, fixed, broken = {}, [], []
            for x, o in zip(shown, shown_old):
                n = now[x["id"]]
                if o != x["gold"] == n and len(fixed) < project.max_right:
                    fixed.append((0, project.show(x, seen) + f"\nannotator label: {n}\nexpert label: {x['gold']}"))
                elif o == x["gold"] != n and len(broken) < project.max_wrong:
                    broken.append((0, project.show(x, seen) + f"\nlabel before: {o}\nlabel after: {n}\nexpert label: {x['gold']}"))
            prompt = fill(_template("repair_prompt.md"), TASK_INSTRUCTIONS=project.instr + project.note, SKILLBOOK=show_skillbook(view(rules)),
                          FIXED_ITEMS=numbered(fixed, "F"), BROKEN_ITEMS=numbered(broken, "B"))
    return out


def build(project, items, label_all, generate, draw):
    """A Playbook from nothing. -> {"rules": [] when neither the edit nor the repair helps}"""
    return revise(project, [], items, label_all, generate, draw)


########## run ##########

class ScreenCalls(Calls):
    tag = TAG


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, projects = ScreenCalls(debate.Cap(cap_usd, before=before)), [TTCW(), FaithBench(), PubHealth()]
    data = {}

    def save():
        (OUT / "screen.json").write_text(json.dumps({"projects": data, "cost": calls.cap.used()}, ensure_ascii=False, indent=1))
    plans = {p.name: p.builds() for p in projects}
    for p in projects:                                                               # step 1
        bal, tests = getattr(p, "balanced", False), {}
        for _, test, _ in plans[p.name]:
            tests.update({x["id"]: x for x in test})
        items = list(tests.values())
        preds = calls.label(p, items, [], "none")
        data[p.name] = {"balanced": bal, "items": [{k: x[k] for k in ("id", "group", "gold")} for x in items], "none": preds, "builds": []}
        data[p.name]["score"] = score(items, preds, bal)
        print(f"[{p.name}] {len(items)} items, no Playbook {data[p.name]['score']:.3f}, no label {preds.count(None)}, spent ${calls.cap.used():.3f}", flush=True)
        save()
    left = [p for p in projects if data[p.name]["score"] < TOO_GOOD]
    for n in range(2):                                                               # step 2: first builds of all, then second builds
        for p in left:
            learn, test, draw = plans[p.name][n]
            b = build(p, learn, lambda ru, name: calls.label(p, learn, ru, f"{n}/{name}"), calls.generate(p, str(n)), draw)
            preds = calls.label(p, test, b["rules"], f"{n}/test") if b["rules"] else calls.label(p, test, [], "none")
            data[p.name]["builds"].append({**b, "test_ids": [x["id"] for x in test], "labels": preds})
            print(f"[{p.name} build {n + 1}] {b['accepted']}, {len(b['rules'])} rules, learn {b['before']:.3f} -> {b['after']:.3f}, "
                  f"spent ${calls.cap.used():.3f}", flush=True)
            save()
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


########## report ##########

def rows_of(d, balanced=None):
    """One row per measured item: gain = mean over the builds that measured it, scaled so that the mean of all rows is the score gain."""
    items = {x["id"]: {**x, "none": p, "after": []} for x, p in zip(d["items"], d["none"])}
    for b in d["builds"]:
        for i, l in zip(b["test_ids"], b["labels"]):
            items[i]["after"].append(l)
    rows = [r for r in items.values() if r["after"]]
    w = weights(rows, d["balanced"] if balanced is None else balanced)
    for r, wi in zip(rows, w):
        r["scale"] = wi * len(rows)
        r["before"] = (r["none"] == r["gold"]) * r["scale"]
        r["with"] = sum(l == r["gold"] for l in r["after"]) / len(r["after"]) * r["scale"]
        r["gain"] = r["with"] - r["before"]
    return rows


def report():
    data = json.loads((OUT / "screen.json").read_text())
    for name, d in data["projects"].items():
        g = Counter(x["gold"] for x in d["items"])
        print(f"{name}: {len(d['items'])} items, {len({x['group'] for x in d['items']})} groups, labels {dict(g)}, no Playbook {d['score']:.3f}")
        print("  errors", dict(Counter(f"{p} <- {x['gold']}" for p, x in zip(d["none"], d["items"]) if p != x["gold"]).most_common(6)))
        if not d["builds"]:
            print("  -> dropped in step 1")
            continue
        for i, b in enumerate(d["builds"]):
            rows = rows_of({**d, "builds": [b]})
            n, (lo, hi) = len(rows), debate.interval(rows, lambda r: r["gain"])
            print(f"  build {i + 1}: {b['accepted']}, {len(b['rules'])} rules, learn {b['before']:.3f} -> {b['after']:.3f}; measured "
                  f"{sum(r['before'] for r in rows) / n:.3f} -> {sum(r['with'] for r in rows) / n:.3f}  gain {sum(r['gain'] for r in rows) / n:+.1%} "
                  f"({lo:+.1%} to {hi:+.1%})  fixed {sum(r['gain'] > 0 for r in rows)} broken {sum(r['gain'] < 0 for r in rows)}")
        for kind, bal in (("score", d["balanced"]), ("other score", not d["balanced"])):
            rows = rows_of(d, bal)
            n, (lo, hi) = len(rows), debate.interval(rows, lambda r: r["gain"])
            gain = sum(r["gain"] for r in rows) / n
            print(f"  {kind:11} ({'mean of the shares found' if bal else 'accuracy'}) {sum(r['before'] for r in rows) / n:.3f} -> "
                  f"{sum(r['with'] for r in rows) / n:.3f}  gain {gain:+.1%} ({lo:+.1%} to {hi:+.1%})" + (f"  -> {verdict(gain, lo)}" if kind == "score" else ""))
    print(f"cost ${data['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
