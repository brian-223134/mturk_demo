"""Preparation for "one Playbook per project" against "one Playbook over all projects" (12-24). Text projects only.

Two questions, answered on items that no edit was chosen on:
  release   HealthFC. The growth experiment stopped improving after round 3, when each update was accepted or rejected as a
            whole. Take the last rejected update of both repeats of the gate arm and judge every edit on its own.
            Measured on the round items that repeat never showed the experts. "Released" = 95% interval of the gain above 0.
  headroom  LFQA and AnnoMI. Does a Playbook raise accuracy at all? "Room" = 95% interval of the gain above 0;
            "unclear" = gain of at least 2 points with an interval that includes 0; otherwise the project should be replaced.
All of this was fixed before the run. HealthFC's holdout, the LFQA test part and the AnnoMI part "main" are never read here.

An edit is judged alone: it stays when it fixes more learning labels than it breaks. The edits that stay are then applied
together; if together they score worse than the best single one, only that one stays.

  LFQA     train part only (23 questions), two folds by question: learn on one, measure on the other, both ways
  AnnoMI   conversations with one annotator: 20 to learn, 40 to measure, 8 therapist utterances each; the rest stays aside

  SB_BUDGET_USD=... ./run_debate_env.sh prep run [--cap 1.5]     # paid; runs/projects/prep.json
  ./run_debate_env.sh prep report
"""
import csv
import hashlib
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

from . import debate, ext, hfc, llm
from .common import PRIMARY, RUNS, read_jsonl
from .ext_book import _template, apply_edits, fill, numbered, show_skillbook
from .hfc_book import FOR_GENERATOR, GEN, MAX_GEN_USD, error_summary
from .render import GUIDE_HEAD

OUT = RUNS / "projects"
TAG = "projects/prep"
MAX_EDITS = 4                # judged per round; the generator is told to start with the larger error direction
ROUND_2_USD = 0.17           # estimated cost of a second LFQA round for one fold, checked before it starts
TEST_USD = 0.10              # kept back for the measurements that are still to come


########## AnnoMI ##########

BEHAVIOURS = ["Reflection", "Question", "Therapist input", "Other"]
ANNOMI_INSTR = """You are given an utterance of a therapist in a counselling conversation (motivational interviewing), with the turns just before it. Choose the main behaviour of the therapist's utterance:
- Reflection: the therapist gives back, in a statement, what the client said or meant.
- Question: the therapist asks the client something.
- Therapist input: the therapist gives information, advice or options, or sets a goal.
- Other: none of these, for example a greeting, a short acknowledgement or small talk.
An utterance can contain several behaviours; choose the main one."""
ANNOMI_PARTS = {"learn": 20, "test": 40}
PER_TALK, BEFORE = 8, 4


def _order(text):
    return hashlib.sha256(("annomi|" + text).encode()).hexdigest()


def load_annomi(path=ext.RAW / "annomi" / "AnnoMI-full.csv"):
    """-> {part: items}. Whole conversations; those with several annotators or shared videos stay in one group."""
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    who, talks = {}, {}
    for r in rows:
        who.setdefault(r["transcript_id"], set()).add(r["annotator_id"])
        talks.setdefault(r["video_url"], {}).setdefault(r["transcript_id"], []).append(r)
    videos = sorted((v for v, ts in talks.items() if all(len(who[t]) == 1 for t in ts)), key=_order)
    parts, at = {}, 0
    for part, n in {**ANNOMI_PARTS, "main": len(videos)}.items():
        parts[part], at = [x for v in videos[at:at + n] for x in _utterances(v, talks[v])], at + n
    return parts


def _utterances(video, talks):
    out = []
    for t, rows in talks.items():
        rows = sorted(rows, key=lambda r: int(r["utterance_id"]))
        for i, r in enumerate(rows):
            if r["interlocutor"] == "therapist":
                turns = [f"{q['interlocutor']}: {q['utterance_text'].strip()}" for q in rows[max(0, i - BEFORE):i]]
                out.append({"id": f"annomi|{t}|{r['utterance_id']}", "group": video,
                            "gold": r["main_therapist_behaviour"].replace("_", " ").capitalize(),
                            "body": "## Turns before\n" + ("\n".join(turns) or "(start of the conversation)")
                                    + f"\n\n## Therapist's utterance to label\n{r['utterance_text'].strip()}"})
    return sorted(sorted(out, key=lambda x: _order(x["id"]))[:PER_TALK], key=lambda x: x["id"])


def annomi_prompt(x, rules):
    guide = "# Annotation guide\n" + GUIDE_HEAD + "\n\n" + "\n".join(f"- {r['text']}" for r in rules) + "\n\n" if rules else ""
    schema = {"reason": "one short sentence", "label": "|".join(BEHAVIOURS)}
    return f"# Task instructions\n{ANNOMI_INSTR}\n\n{guide}# Item\n{x['body']}\n\n# Required output (JSON)\n{json.dumps(schema)}"


def parse_behaviour(raw):
    try:
        said = str(llm.parse_json(raw).get("label")).strip().lower()
    except (ValueError, AttributeError):
        return None
    return next((b for b in BEHAVIOURS if b.lower() == said), None)


########## projects: a list of items, and a way to label them ##########

class Project:
    """items: {"id", "group", "gold", ...}. requests(items, rules) -> [(prompt, [item index], parse(raw) -> labels)]."""
    max_wrong = max_right = 40
    note = ""

    def show(self, x, seen):
        return x["body"]


class HealthFC(Project):
    name, instr, note = "healthfc", hfc.INSTR, FOR_GENERATOR

    def requests(self, items, rules):
        return [(hfc.label_prompt(x, rules), [i], lambda raw, x=x: [hfc.parse_label(raw, x)["label"]]) for i, x in enumerate(items)]

    def show(self, x, seen):
        return hfc.item_text(x) + f"\nexpert explanation: {x['explanation']}"


class AnnoMI(Project):
    name, instr = "annomi", ANNOMI_INSTR

    def requests(self, items, rules):
        return [(annomi_prompt(x, rules), [i], lambda raw: [parse_behaviour(raw)]) for i, x in enumerate(items)]


class LFQA(Project):
    """One request holds all sentences of an answer, as in sb/ext.py. The documents are long, so the generator sees fewer items."""
    name, instr, max_wrong, max_right = "lfqa", ext.INSTR["lfqa"], 20, 12

    @staticmethod
    def items(split="train"):
        out = []
        for c in ext.calls("lfqa", split):
            for n, u in enumerate(c["units"]):
                g = ext.gold_main("lfqa", u)
                if g is not None:                            # no majority among the experts: nothing to learn or to score
                    out.append({"id": f"{c['id']}|{u['key']}", "group": c["group"], "near": c["id"], "gold": g, "call": c, "n": n, "unit": u})
        return out

    def requests(self, items, rules):
        by = {}
        for i, x in enumerate(items):
            by.setdefault(x["call"]["id"], []).append(i)
        out = []
        for ids in by.values():
            c = items[ids[0]]["call"]
            out.append((ext.prompt1("lfqa", c, [r["text"] for r in rules] if rules else None), ids,
                        lambda raw, c=c, ids=ids: [ext.parse1("lfqa", c, raw)[items[i]["n"]] for i in ids]))
        return out

    def show(self, x, seen):
        """The documents only the first time; `seen` is shared by the items of one prompt."""
        c = x["call"]
        new = c["id"] not in seen
        name = seen.setdefault(c["id"], f"answer {len(seen) + 1}")
        head = f"{name}\n{c['item'].rstrip()}" if new else f"{name} (question, documents and sentences as shown before)"
        return f"{head}\n\nsentence to label: {x['unit']['key']} ({x['unit']['text']})\nindividual expert labels: {x['unit']['ratings']}"


########## one round: propose edits, judge each alone ##########

def pick(items, preds, seed, max_wrong, max_right):
    """Mislabeled items, and correct ones: those next to a mislabeled one first, then a random draw."""
    rng, near = random.Random(seed), lambda x: x.get("near", x["group"])
    wrong = [i for i, x in enumerate(items) if preds[i] != x["gold"]]
    wrong = sorted(rng.sample(wrong, min(max_wrong, len(wrong))))
    close = {near(items[i]) for i in wrong}
    right = [i for i, x in enumerate(items) if preds[i] == x["gold"]]
    rng.shuffle(right)
    return wrong, sorted(sorted(right, key=lambda i: near(items[i]) not in close)[:max_right])


def edit_prompt(project, items, preds, rules, seed, rejected=()):
    wrong, right = pick(items, preds, seed, project.max_wrong, project.max_right)
    seen = {}

    def text(i):
        return project.show(items[i], seen) + f"\nannotator label: {preds[i]}\nexpert label: {items[i]['gold']}"
    return fill(_template("skillbook_edit_prompt.md"), TASK_INSTRUCTIONS=project.instr + project.note,
                CURRENT_SKILLBOOK=show_skillbook(rules), ERROR_SUMMARY=error_summary(items, preds),
                MISLABELED_ITEMS=numbered([(i, text(i)) for i in wrong]), CORRECT_ITEMS=numbered([(i, text(i)) for i in right], "C"),
                REJECTED_EDITS=json.dumps(list(rejected), ensure_ascii=False, indent=1) if rejected else "(none)")


def judge_each(rules, edits, items, old, label_all):
    """-> (rules, preds, log). label_all(rules, name) -> labels."""
    def change(new):
        return {"fixed": sum(a != x["gold"] == b for a, b, x in zip(old, new, items)),
                "broken": sum(a == x["gold"] != b for a, b, x in zip(old, new, items))}

    def alone(n):
        cand, applied, _ = apply_edits(rules, [edits[n]])
        if not applied:
            return None
        preds = label_all(cand, f"edit{n + 1}")
        return {"edit": edits[n], "rules": cand, "preds": preds, **change(preds)}
    tried = [t for t in map(alone, range(len(edits))) if t]
    net = lambda t: t["fixed"] - t["broken"]
    good = [t for t in tried if net(t) > 0]
    log = {"edits": [{k: t[k] for k in ("edit", "fixed", "broken")} | {"stays": t in good} for t in tried]}
    if not good:
        return rules, old, {**log, "kept": 0}
    best = max(good, key=net)
    if len(good) > 1:
        both, _, _ = apply_edits(rules, [t["edit"] for t in good])
        preds = label_all(both, "together")
        together = {"rules": both, "preds": preds, **change(preds)}
        log["together"] = change(preds)
        if net(together) >= net(best):
            return both, preds, {**log, "kept": len(good)}
    return best["rules"], best["preds"], {**log, "kept": 1}


def learn(project, items, label_all, generate, rounds=2, go_on=lambda n: True):
    """A Playbook from nothing. go_on(round) may stop before a round starts, never inside one."""
    rules, preds, log, rejected = [], label_all([], "none"), [], []
    ok = lambda: sum(p == x["gold"] for p, x in zip(preds, items)) / len(items)
    first = ok()
    for n in range(1, rounds + 1):
        if n > 1 and not go_on(n):
            log.append({"round": n, "skipped": "budget"})
            break
        edits = generate(edit_prompt(project, items, preds, rules, n, rejected), f"round{n}")["edits"][:MAX_EDITS]
        rules, preds, one = judge_each(rules, edits, items, preds, lambda ru, name, n=n: label_all(ru, f"round{n}/{name}"))
        rejected += [e["edit"] for e in one["edits"] if not e["stays"]]
        log.append({"round": n, **one, "learn_score": ok()})
    return {"rules": rules, "rounds": log, "learn_n": len(items), "learn_without": first, "learn_with": ok()}


########## calls ##########

class Calls:
    tag = TAG
    slots = nullcontext()                                    # a semaphore when several of these run side by side

    def __init__(self, cap):
        self.cap = cap

    def left(self):
        return self.cap.usd - self.cap.used()

    def label(self, project, items, rules, tag):
        ask, out = debate.caller(self.cap, f"{self.tag}/{project.name}/{tag}", [], tries=4), [None] * len(items)

        def one(req):
            prompt, ids, parse = req
            try:
                with self.slots:
                    raw = ask(PRIMARY, "label", [{"role": "user", "content": prompt}])
            except llm.LLMError as e:
                print("  no label:", items[ids[0]]["id"], str(e)[:120], flush=True)
                return
            for i, label in zip(ids, parse(raw)):
                out[i] = label
        with ThreadPoolExecutor(24) as ex:
            list(ex.map(one, project.requests(items, rules)))
        return out

    def generate(self, project, tag):
        def generate(prompt, name):
            (OUT / f"prompt_{project.name}_{tag}_{name}.md".replace("/", "_")).write_text(prompt, encoding="utf-8")
            for n in range(2):                               # a reply without usable JSON is asked once more
                with self.cap.hold(MAX_GEN_USD):
                    raw, _ = llm.chat([{"role": "user", "content": prompt}], {**GEN, **({"user": "retry"} if n else {})},
                                      f"{self.tag}/gen/{project.name}/{tag}/{name}", retries=1)
                try:
                    obj = llm.parse_json(raw)
                    if isinstance(obj.get("edits"), list):
                        return obj
                except ValueError:
                    pass
            raise llm.LLMError("the generator gave no edits")
        return generate


def measured(items, before, after):
    return [{"id": x["id"], "group": x["group"], "gold": x["gold"], "before": a, "after": b,
             "gain": (b == x["gold"]) - (a == x["gold"])} for x, a, b in zip(items, before, after)]


########## the two questions ##########

def stalled(grown, parts, repeat):
    """The last update of a repeat of the gate arm: Playbook, items it was judged on, and round items nobody reviewed."""
    versions = grown["arms"][f"{repeat}/gate"]
    reviewed = {i for v in versions for i in v["reviewed"]}
    by = {x["id"]: x for p in debate.ROUNDS for x in parts[p]}
    seen = list(parts["seed"]) + [x for v in versions for x in parts[v["part"]] if x["id"] in set(v["reviewed"])]
    assert versions[-1]["update"]["accepted"] is None and versions[-1]["rules"] == versions[-2]["rules"]
    return versions[-1]["rules"], seen, [x for i, x in by.items() if i not in reviewed]


def release(calls):
    """The rejected edits are read back from the cache of the growth experiment, so both ways judge the same edits."""
    from . import grow
    grown, parts, p, out = json.loads((debate.OUT / "grow.json").read_text()), hfc.split(hfc.load()), HealthFC(), {}
    for rep in grow.REPEATS:
        rules, seen, unseen = stalled(grown, parts, rep)
        edits = []

        def generate(prompt, name):
            obj = grow.Calls(calls.cap).generate(f"{rep}/gate/v5")(prompt, name)
            if name == "edit":
                edits.extend(obj["edits"])
            return obj
        whole = {}

        def label_whole(ru, name):
            whole[name] = calls.label(p, seen, ru, f"{rep}/whole")
            return whole[name]
        same, log = grow.update(rules, seen, label_whole, generate, seed=5)
        assert same == rules
        new, preds, each = judge_each(rules, edits, seen, whole["now"], lambda ru, name: calls.label(p, seen, ru, f"{rep}/{name}"))
        turned = calls.label(p, seen, rules[::-1], f"{rep}/reversed") if rep == "a" else None
        out[rep] = {"rules_before": rules, "rules": new, "whole": log, "each": each,
                    "reversed": turned and measured(seen, whole["now"], turned),
                    "learn": measured(seen, whole["now"], preds),
                    "test": measured(unseen, calls.label(p, unseen, rules, f"{rep}/test/before"),
                                     calls.label(p, unseen, new, f"{rep}/test/after"))}
        print(f"[healthfc {rep}] {each['kept']} edits stay of {len(each['edits'])}, spent ${calls.cap.used():.3f}", flush=True)
    return out


def folds(items):
    """Two halves by question, each about half of the items."""
    n, sides = Counter(x["group"] for x in items), ([], [])
    for g in sorted(n, key=lambda g: (-n[g], g)):
        min(sides, key=lambda s: sum(n[q] for q in s)).append(g)
    return [[x for x in items if x["group"] in set(s)] for s in sides]


def headroom(calls, project, learn_items, test_items, tag, go_on=lambda n: True):
    book = learn(project, learn_items, lambda ru, name: calls.label(project, learn_items, ru, f"{tag}/{name}"),
                 calls.generate(project, tag), go_on=go_on)
    before = calls.label(project, test_items, [], f"{tag}/test/none")
    after = calls.label(project, test_items, book["rules"], f"{tag}/test/book") if book["rules"] else before
    print(f"[{project.name} {tag}] {len(book['rules'])} rules, learn {book['learn_without']:.3f} -> {book['learn_with']:.3f}, "
          f"spent ${calls.cap.used():.3f}", flush=True)
    return {"book": book, "test": measured(test_items, before, after)}


def run(cap_usd):
    OUT.mkdir(parents=True, exist_ok=True)
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, data = Calls(debate.Cap(cap_usd, before=before)), {}

    def save(name, value):
        data[name] = value
        (OUT / "prep.json").write_text(json.dumps({**data, "cost": calls.cap.used()}, ensure_ascii=False, indent=1))
    a = load_annomi()
    save("annomi", {"one": headroom(calls, AnnoMI(), a["learn"], a["test"], "one")})
    save("healthfc", release(calls))
    x, y = folds(LFQA.items())
    go_on = lambda n: calls.left() >= ROUND_2_USD + TEST_USD
    save("lfqa", {})
    for name, li, te in (("one", x, y), ("two", y, x)):
        save("lfqa", {**data["lfqa"], name: headroom(calls, LFQA(), li, te, name, go_on)})
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


########## report ##########

def verdict(gain, lo):
    return "room" if lo > 0 else "unclear" if gain >= 0.02 else "no room"


def summary(rows):
    n = len(rows)
    lo, hi = debate.interval(rows, lambda r: r["gain"])
    return {"n": n, "groups": len({r["group"] for r in rows}), "before": sum(r["before"] == r["gold"] for r in rows) / n,
            "after": sum(r["after"] == r["gold"] for r in rows) / n, "gain": sum(r["gain"] for r in rows) / n, "lo": lo, "hi": hi,
            "fixed": sum(r["gain"] == 1 for r in rows), "broken": sum(r["gain"] == -1 for r in rows)}


def line(name, rows):
    s = summary(rows)
    print(f"  {name:26} n {s['n']} ({s['groups']} groups)  {s['before']:.3f} -> {s['after']:.3f}  gain {s['gain']:+.1%} "
          f"({s['lo']:+.1%} to {s['hi']:+.1%})  fixed {s['fixed']} broken {s['broken']}")
    return s


def report():
    data = json.loads((OUT / "prep.json").read_text())
    print("release: HealthFC, edits judged one by one instead of as a whole")
    for rep, d in data["healthfc"].items():
        print(f" repeat {rep}: whole update {[round(t['score'] - d['whole']['before'], 3) for t in d['whole']['tries']]}; alone",
              [f"+{e['fixed']}-{e['broken']}{'*' if e['stays'] else ''}" for e in d["each"]["edits"]], "together", d["each"].get("together"))
        line("learning items", d["learn"])
        line("items nobody reviewed", d["test"])
        if d["reversed"]:
            r = d["reversed"]
            print(f"  same rules in reversed order: {sum(x['before'] != x['after'] for x in r)} of {len(r)} labels change,",
                  f"fixed {sum(x['gain'] == 1 for x in r)} broken {sum(x['gain'] == -1 for x in r)}")
    s = line("both repeats", [r for d in data["healthfc"].values() for r in d["test"]])
    print("  ->", "released" if s["lo"] > 0 else "not shown")
    for name in ("lfqa", "annomi"):
        print(f"headroom: {name}")
        for part, d in data[name].items():
            for r in d["book"]["rounds"]:
                print(f"  {part} round {r['round']}:", r.get("skipped") or
                      ([f"+{e['fixed']}-{e['broken']}{'*' if e['stays'] else ''}" for e in r["edits"]], r.get("together"), round(r["learn_score"], 3)))
            line(part, d["test"])
        rows = [r for d in data[name].values() for r in d["test"]]
        s = line("all", rows)
        for side in ("before", "after"):
            print(f"  {side}: errors", dict(Counter(f"{r[side]} <- {r['gold']}" for r in rows if r[side] != r["gold"]).most_common(6)))
        print("  ->", verdict(s["gain"], s["lo"]))
    print(f"cost ${data['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
