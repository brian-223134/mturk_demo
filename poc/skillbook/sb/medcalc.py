"""Does expert knowledge build up in the Playbook on a task with an objective answer? Pilot on MedCalc-Bench Verified (12-25)

An agent reads a patient note and computes a clinical value. The answer is a number, right or wrong within the tolerance of the dataset, and
the same calculators come back with other patients. Until now the generator had to write rules that hold for many items and name no topic, so
exceptions were dropped. Four conditions, the same evaluation items:
  none    nothing
  spec    the published implementation of the calculator. The answers of the dataset come from this code, so it is close to a ceiling
  rules   the Playbook format used so far (sb/ext_book.py: rules supported by two items or more, no topics), all rules in every prompt
  cases   general principles + knowledge about one calculator + edge cases (one item is enough: when, do, why). An entry about a calculator
          is shown only with items of that calculator
Learning: ROUNDS rounds; per round two items of each of the 20 learned calculators, one of them an edge item where there is one. The agent
answers with its current Playbook, the generator sees the wrong answers beside the expert's working. Both formats see the same items. A
round's edits are dropped when the agent then gets fewer of the round's items right.
Evaluation: 8 items (up to 3 edge items) for each learned calculator, and for the 7 calculators left over, which never appear while learning.
No patient note is shared with the learning items. Everything comes from the train file; the test file stays untouched for a main experiment.
Edge item, defined before any model answer: the expert's working has a step that fewer than RARE of the calculator's items have (numbers removed).

Fixed before the run (learned calculators, calculators redrawn):
  spec minus none    must be above 0, otherwise knowledge is not what the agent lacks here
  cases minus none   95% interval above 0 = "knowledge builds up"; then a main experiment on the test file is worth its cost
  cases minus rules  95% interval above 0 = "keeping edge cases and calculator knowledge is better than general rules only"
Beside them: edge and ordinary items, calculators not learned (only the general principles can help there). If the cap allows: the cases
Playbook after rounds 1 and 2, and spec + cases (what the Playbook adds to the published knowledge).

Looked at after the run, so not part of the criteria: some notes carry a unit typo (sodium 129 mg/dL) that the dataset converts literally, which
gives an impossible value as the expected answer. Such items are rare (under 1%) but edge items collect them. The report repeats the
comparisons without them, and separately for calculators that have an entry of their own in the Playbook and those that do not.

  SB_BUDGET_USD=... ./run_debate_env.sh medcalc probe | run [--cap 1.8]     # paid; writes runs/projects/medcalc.json
  ./run_debate_env.sh medcalc report
"""
import csv
import json
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import cumulate as M, debate, llm
from .common import PRIMARY, ROOT, read_jsonl
from .ext_book import _template, apply_edits, fill, numbered, show_skillbook
from .hfc_book import GEN, MAX_GEN_USD
from .projects import OUT

TAG = "projects/medcalc"
DATA = ROOT / "ext_data" / "raw" / "medcalc"
FORMATS = ("rules", "cases")
ROUNDS, LEARNED, NEW, EVAL, EVAL_EDGE = 3, 20, 8, 8, 3
RARE = 0.10
MAX_SPEC = 9000                                              # characters; the longest scores cost more than a pilot can pay
MAX_CALL_USD = 0.005
HELPERS = {"rounding", "unit_converter_new", "age_conversion", "weight_conversion", "height_conversion", "convert_temperature"}
SCORES = ("risk", "severity", "diagnosis")                   # categories whose calculators add points; the others are equations
PER_L = ("meq/l", "mmol/l")
POSSIBLE = {"sodium": (90, 200, PER_L), "chloride": (60, 150, PER_L), "bicarbonate": (2, 60, PER_L), "albumin": (0.8, 7, ("g/dl",)),
            "albmumin": (0.8, 7, ("g/dl",)), "creatinine": (0.1, 30, ("mg/dl",)), "bilirubin": (0.05, 60, ("mg/dl",)), "glucose": (10, 2500, ("mg/dl",)),
            "calcium": (3, 20, ("mg/dl",)), "urea": (1, 300, ("mg/dl",)), "cholesterol": (40, 900, ("mg/dl",))}   # "albmumin" is how the dataset spells it
CONVERTED = re.compile(r"converts to\s+(-?\d[\d.]*(?:e[-+]?\d+)?)\s*(\S+)\s+([A-Za-z ]+?)\s*/\s*([A-Za-z]+)", re.I)
INSTR = ("Read the patient note and compute the clinical value that the question asks for. Take the values from the note, use the formula or the "
         "criteria of the named calculator, and give the final number.")


########## items ##########

def steps_of(solution):
    """The expert's working as a set of steps without numbers."""
    out = set()
    for s in re.split(r"(?<=[a-z\)\]])[.;]\s+|\n+", solution):
        s = re.sub(r"[^a-z#%<> ]+", " ", re.sub(r"\(?-?\d[\d.,/]*\)?", "#", s.lower()))
        s = " ".join(re.sub(r"(# ?[^a-z]*)+", "# ", s).split())
        if len(s) > 12:
            out.add(s)
    return out


def unit_typo(calc, solution):
    """Does the expert's working convert a lab value into one that no patient can have? Urine values (excretion) have other ranges."""
    if "Excretion" in calc:
        return False
    for value, unit, name, volume in CONVERTED.findall(solution):
        for k, (lo, hi, units) in POSSIBLE.items():
            if k in name.lower() and f"{unit}/{volume}".lower() in units and not lo <= float(value) <= hi:
                return True
    return False


def load(path=None):
    csv.field_size_limit(10 ** 9)
    with open(path or DATA / "train.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    by = defaultdict(list)
    for r in rows:
        by[r["Calculator Name"]].append({
            "id": r["Row Number"], "calc": r["Calculator Name"], "score": r["Category"] in SCORES, "template": r["Note Type"] == "Template",
            "group": " ".join(r["Patient Note"].split())[:300], "note": r["Patient Note"].strip(), "question": r["Question"].strip(),
            "gold": r["Ground Truth Answer"], "low": r["Lower Limit"], "high": r["Upper Limit"], "solution": r["Ground Truth Explanation"].strip()})
    for items in by.values():
        mine = [steps_of(x["solution"]) for x in items]
        seen = Counter(s for st in mine for s in st)
        for x, st in zip(items, mine):
            x["edge"] = any(seen[s] / len(items) < RARE for s in st)
            x["typo"] = unit_typo(x["calc"], x["solution"])
    return dict(by)


def spec(calc, folder=None):
    """Code of the calculator, with the other calculators it uses and without the unit helpers."""
    folder = folder or DATA / "calculators"
    files = {v["calculator name"]: v["file path"] for v in json.loads((folder / "name_to_python.json").read_text()).values()}
    first = files[calc].split("/")[-1][:-3]
    todo, done, out = [first], set(), []
    while todo:
        name = todo.pop(0)
        if name in done or name in HELPERS or not (folder / f"{name}.py").exists():
            continue
        done.add(name)
        code = (folder / f"{name}.py").read_text(encoding="utf-8")
        todo += re.findall(r"^(?:import|from) (\w+)", code, re.M)
        out.append("\n".join(l.rstrip() for l in code.splitlines() if l.strip() and not re.match(r"(import|from) \w+", l)))
    return "\n\n".join(out)


def split(by, specs, seed=0):
    """-> {"learned": [calculators], "new": [...], "rounds": [[items]], "eval": [items]}"""
    rng, need = random.Random(seed), 2 * ROUNDS + EVAL
    fit = [c for c in sorted(by) if len(by[c]) >= 3 * need and not any(x["template"] for x in by[c]) and len(specs[c]) <= MAX_SPEC]
    learned, new = [], []
    for score in (True, False):
        some = [c for c in fit if by[c][0]["score"] == score]
        rng.shuffle(some)
        learned += some[:LEARNED // 2]
        new += some[LEARNED // 2:(LEARNED + NEW) // 2]
    rounds, used = [[] for _ in range(ROUNDS)], set()

    def take(pool, n):
        out = []
        for x in pool:
            if len(out) < n and x["group"] not in used:
                used.add(x["group"])
                out.append(x)
        return out
    pools = {c: rng.sample(by[c], len(by[c])) for c in learned + new}
    for c in learned:
        for r in rounds:
            one = take([x for x in pools[c] if x["edge"]], 1)
            r += one + take([x for x in pools[c] if not x["edge"]], 2 - len(one))
    ev = []
    for c in learned + new:
        rare = take([x for x in pools[c] if x["edge"]], EVAL_EDGE)
        ev += rare + take([x for x in pools[c] if not x["edge"]], EVAL - len(rare))
    return {"learned": learned, "new": new, "rounds": rounds, "eval": ev}


########## answers ##########

def number(v):
    m = re.search(r"-?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?|-?\.\d+", str(v))
    return float(m.group(0).replace(",", "")) if m else None


def right(x, answer):
    v = number(answer) if answer is not None else None
    lo, hi = sorted((float(x["low"]), float(x["high"])))
    return v is not None and lo - 1e-6 <= v <= hi + 1e-6


def parse(raw):
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        return {"steps": str(obj.get("steps") or ""), "answer": obj.get("answer")}
    except (ValueError, AttributeError):
        m = re.search(r'"answer"\s*:\s*"?([^",}]+)', raw)
        return {"steps": raw[:600], "answer": m.group(1) if m else None}


########## what the agent reads ##########

def entry(e):
    text = f"When {e['when']}: {e['do']}" if e.get("when") else e["do"]
    return text + (f" (Why: {e['why']})" if e.get("why") else "")


def view(fmt, book, calc):
    """The Playbook as shown with one item."""
    if fmt == "rules":
        return "\n".join(f"- {r['text']}" for r in book)
    parts = [("General", [e for e in book if e["kind"] == "general"]),
             (f"This calculator: {calc}", [e for e in book if e["kind"] == "calculator" and e["calculator"] == calc]),
             ("Edge cases of this calculator", [e for e in book if e["kind"] == "edge" and e["calculator"] == calc])]
    return "\n\n".join(f"## {title}\n" + "\n".join(f"- {entry(e)}" for e in es) for title, es in parts if es)


def prompt(x, playbook="", spec_text=""):
    parts = ["# Task\n" + INSTR]
    if playbook:
        parts.append("# Playbook\nWhat earlier work with experts taught about this task. Follow it where it applies.\n\n" + playbook)
    if spec_text:
        parts.append("# Published implementation of the calculator\n" + spec_text)
    parts += ["# Patient note\n" + x["note"], "# Question\n" + x["question"],
              '# Required output (JSON)\n{"steps": "your working in at most 150 words: values taken from the note, formula or criteria, arithmetic", '
              '"answer": "the final number only, without a unit"}']
    return "\n\n".join(parts)


########## what the generator reads ##########

def shown(x, a, working=True):
    lines = [f"calculator: {x['calc']}", f"question: {x['question']}"]
    if working:
        lines += [f"agent's working: {a['steps'][:700]}"]
    return "\n".join(lines + [f"agent's answer: {a['answer']}", f"expert's working: {x['solution'][:2200]}" if working else "", f"expert's answer: {x['gold']}"])


FOR_RULES = ("\n\n(For you only: here a label is the number that the annotator computes. The annotator sees the patient note and the question; the "
             "expert's working is not shown to the annotator.)")
CASES_PROMPT = """# Role
You keep the Playbook of an agent that reads patient notes and computes clinical values. What experts know reaches the agent only through this Playbook. The agent will meet the same calculators with other patients, and calculators that are not listed here.

# Input
- CURRENT PLAYBOOK: the entries so far, each with an id. May be empty.
- WRONG ANSWERS: items the agent got wrong this round, with its working and the expert's working.

# Three kinds of entries
- "general": a principle that holds for every calculator, such as how to read values from a note or what to do when something is not mentioned. At least two items must support it.
- "calculator": what the agent did not know about one calculator: the exact formula, coefficients, cut-offs, criteria, definitions or the convention the expert follows. One item is enough.
- "edge": a situation within one calculator that the usual procedure does not settle, and how the expert settles it. One item is enough. "when" says how to recognize the situation in a new note.

# Rules
- For each item find the first step where the two workings part, and write down the knowledge that would have prevented it. If the agent only slipped in arithmetic, write nothing.
- Keep detail. State formulas, coefficients, units and cut-offs exactly as the expert uses them. Do not shorten an entry when revising it.
- Do not put a patient's own values or an item's answer into an entry.
- Do not repeat an entry. Revise it when an item shows that it is incomplete or wrong; remove it only when it is wrong.
- Copy the calculator name exactly.

# Output
JSON only: {"edits": [{"op": "add", "kind": "general" | "calculator" | "edge", "calculator": name or null, "when": situation or null, "do": what to do or know, "why": the expert's reason or null, "items": [numbers]} | {"op": "revise", "id": entry id, "when": ..., "do": ..., "why": ..., "items": [numbers]} | {"op": "remove", "id": entry id}]}

# Current Playbook
{PLAYBOOK}

# Wrong answers
{WRONG}
"""


def show_cases(book):
    return "\n".join(f"[{e['rid']}] ({e['kind']}{', ' + e['calculator'] if e['calculator'] else ''}) {entry(e)}" for e in book) or "(empty)"


def apply_cases(book, edits, calcs):
    """-> (entries, notes about edits that were left out)"""
    out, notes = [dict(e) for e in book], []
    by = {e["rid"]: e for e in out}
    nxt = max([int(e["rid"][1:]) for e in out] + [0]) + 1
    clean = lambda v: " ".join(str(v).split()) if v else None
    for e in edits or []:
        op, do = e.get("op"), clean(e.get("do"))
        if op == "remove" and e.get("id") in by:
            out.remove(by.pop(e["id"]))
        elif op == "revise" and e.get("id") in by and do:
            by[e["id"]].update(when=clean(e.get("when")), do=do, why=clean(e.get("why")))
        elif op == "add" and do:
            kind, calc, items = e.get("kind"), e.get("calculator"), e.get("items") or []
            if kind == "general" and len(items) >= 2:
                calc = None
            elif kind not in ("calculator", "edge") or calc not in calcs:
                notes.append(f"skipped {kind} for {calc} with {len(items)} items")
                continue
            by[f"K{nxt}"] = new = {"rid": f"K{nxt}", "kind": kind, "calculator": calc, "when": clean(e.get("when")), "do": do, "why": clean(e.get("why"))}
            out.append(new)
            nxt += 1
        else:
            notes.append(f"skipped {op} {e.get('id', '')}")
    return out, notes


def edit(fmt, book, items, answers, generate, rejected):
    """One round of edits -> (new Playbook, notes)"""
    wrong = [(i, shown(x, a)) for i, (x, a) in enumerate(zip(items, answers)) if not right(x, a["answer"])]
    if not wrong:
        return book, ["nothing wrong"]
    if fmt == "cases":
        reply = generate(CASES_PROMPT.replace("{PLAYBOOK}", show_cases(book)).replace("{WRONG}", numbered(wrong)))
        return apply_cases(book, reply["edits"], {x["calc"] for x in items})
    good = [(i, shown(x, a, False)) for i, (x, a) in enumerate(zip(items, answers)) if right(x, a["answer"])]
    reply = generate(fill(_template("skillbook_edit_prompt.md"), TASK_INSTRUCTIONS=INSTR + FOR_RULES, CURRENT_SKILLBOOK=show_skillbook(book),
                          ERROR_SUMMARY=f"Agreement with the experts: {len(good)} of {len(items)} answers.", MISLABELED_ITEMS=numbered(wrong),
                          CORRECT_ITEMS=numbered(good, "C"), REJECTED_EDITS=json.dumps(rejected, ensure_ascii=False) if rejected else "(none)"))
    rules, _, notes = apply_edits(book, reply["edits"])
    return rules, notes


def learn(fmt, rounds, answer_all, generate, say=print):
    """-> [the Playbook after each round, with what happened]"""
    book, log, rejected = [], [], []
    count = lambda items, answers: sum(right(x, a["answer"]) for x, a in zip(items, answers))
    for n, items in enumerate(rounds, 1):
        before = answer_all(items, fmt, book, f"{n}")
        new, notes = edit(fmt, book, items, before, lambda p: generate(p, f"{fmt}/{n}"), rejected)
        after = answer_all(items, fmt, new, f"{n}after") if new != book else before
        ok = count(items, after) >= count(items, before)
        if not ok:
            rejected.append([e for e in new if e not in book])
        log.append({"round": n, "right_before": count(items, before), "right_after": count(items, after), "n": len(items), "kept": ok, "notes": notes,
                    "book": new if ok else book, "tried": new})
        book = log[-1]["book"]
        say(f"[{fmt} round {n}] {log[-1]['right_before']} -> {log[-1]['right_after']} of {len(items)}, {'kept' if ok else 'dropped'}, {len(book)} entries")
    return log


########## run ##########

class Agent:
    def __init__(self, cap, specs, tag=TAG):
        self.cap, self.specs, self.tag = cap, specs, tag

    def answer(self, items, fmt="none", book=(), tag="", with_spec=False):
        ask = debate.caller(self.cap, f"{self.tag}/{tag}", [], tries=4, usd=MAX_CALL_USD)

        def one(x):
            text = prompt(x, view(fmt, book, x["calc"]) if book else "", self.specs[x["calc"]] if with_spec else "")
            try:
                return parse(ask(PRIMARY, "answer", [{"role": "user", "content": text}]))
            except llm.LLMError as e:
                print("  no answer:", x["id"], str(e)[:100], flush=True)
                return {"steps": "", "answer": None}
        with ThreadPoolExecutor(24) as ex:
            return list(ex.map(one, items))

    def generate(self, text, name):
        (OUT / f"prompt_medcalc_{name.replace('/', '_')}.md").write_text(text, encoding="utf-8")
        for n in range(2):                                   # a reply without usable JSON is asked once more
            with self.cap.hold(MAX_GEN_USD):
                raw, _ = llm.chat([{"role": "user", "content": text}], {**GEN, **({"user": "retry"} if n else {})}, f"{self.tag}/gen/{name}", retries=1)
            try:
                obj = llm.parse_json(raw)
                if isinstance(obj.get("edits"), list):
                    return obj
            except ValueError:
                pass
        raise llm.LLMError("the generator gave no edits")


def prepare():
    by = load()
    specs = {c: spec(c) for c in by}
    return split(by, specs), specs


def _agent(cap_usd, specs):
    return Agent(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))), specs)


def probe(cap_usd, n=8):
    data, specs = prepare()
    agent, items = _agent(cap_usd, specs), data["rounds"][0][:n]
    for x, a in zip(items, agent.answer(items, tag="learn/none/1")):
        print(f"{x['calc'][:40]:40} edge {x['edge']!s:5} gold {x['gold'][:9]:9} answer {str(a['answer'])[:12]:12} {right(x, a['answer'])}  {a['steps'][:160]!r}")
    print(f"cost ${agent.cap.used():.4f}")


def run(cap_usd):
    data, specs = prepare()
    agent, ev = _agent(cap_usd, specs), data["eval"]
    seen = [i for i, x in enumerate(ev) if x["calc"] in data["learned"]]
    result = {"learned": data["learned"], "new": data["new"], "learn": {}, "answers": {},
              "eval": [{k: x[k] for k in ("id", "calc", "score", "edge", "typo", "gold", "low", "high")} for x in ev]}

    def save(name=None, answers=None):
        if name:
            result["answers"][name] = answers
            print(f"[{name}] {sum(right(x, a['answer']) for x, a in zip(ev, answers) if a)} right of {sum(a is not None for a in answers)}, spent ${agent.cap.used():.3f}", flush=True)
        result["cost"] = agent.cap.used()
        (OUT / "medcalc.json").write_text(json.dumps(result, ensure_ascii=False))

    def on_seen(*args, **kw):
        got = iter(agent.answer([ev[i] for i in seen], *args, **kw))
        mine = set(seen)
        return [next(got) if i in mine else None for i in range(len(ev))]
    try:
        save("none", agent.answer(ev, tag="eval/none"))
        save("spec", agent.answer(ev, tag="eval/spec", with_spec=True))
        for fmt in FORMATS:
            result["learn"][fmt] = learn(fmt, data["rounds"], lambda items, f, book, n: agent.answer(items, f, book, f"learn/{f if book else 'none'}/{n}"), agent.generate)
            save()
        for fmt in FORMATS:
            save(fmt, agent.answer(ev, fmt, result["learn"][fmt][-1]["book"], f"eval/{fmt}"))
        books = [r["book"] for r in result["learn"]["cases"]]
        save("cases_1", on_seen("cases", books[0], "eval/cases_1"))
        save("spec_cases", on_seen("cases", books[-1], "eval/spec_cases", with_spec=True))
        save("cases_2", on_seen("cases", books[1], "eval/cases_2"))
    except debate.CapReached as e:
        print("stopped:", e)
    save()
    print(f"cost ${agent.cap.used():.4f} of ${cap_usd}")


########## report ##########

def score(result, name, pick):
    got = [right(x, a["answer"]) for x, a in zip(result["eval"], result["answers"][name]) if a is not None and pick(x)]
    return sum(got) / len(got) if got else None


def diff(result, plus, minus, pick):
    """-> (difference, low, high), calculators redrawn"""
    rows = [{"group": x["calc"], "id": x["id"], "d": right(x, a["answer"]) - right(x, b["answer"])}
            for x, a, b in zip(result["eval"], result["answers"][plus], result["answers"][minus]) if a is not None and b is not None and pick(x)]
    return sum(r["d"] for r in rows) / len(rows), *M.interval([{"project": "", "repeat": "", "order": "", "rows": rows}])


def picks(result):
    learned = set(result["learned"])
    seen = lambda x: x["calc"] in learned
    own = {e["calculator"] for log in [result["learn"].get("cases")] if log for e in log[-1]["book"]}
    return {"learned": seen, "learned, edge": lambda x: seen(x) and x["edge"], "learned, ordinary": lambda x: seen(x) and not x["edge"],
            "learned, scores": lambda x: seen(x) and x["score"], "learned, equations": lambda x: seen(x) and not x["score"], "not learned": lambda x: not seen(x),
            "no unit typo": lambda x: seen(x) and not x["typo"], "edge, no unit typo": lambda x: seen(x) and x["edge"] and not x["typo"],
            "has own entry": lambda x: seen(x) and x["calc"] in own, "no own entry": lambda x: seen(x) and x["calc"] not in own}


def report():
    result = json.loads((OUT / "medcalc.json").read_text())
    if "typo" not in result["eval"][0]:                      # results saved before the check existed
        typo = {x["id"]: x["typo"] for items in load().values() for x in items}
        result["eval"] = [{**x, "typo": typo[x["id"]]} for x in result["eval"]]
    names, by = list(result["answers"]), picks(result)
    print("accuracy   " + "  ".join(names))
    for k, p in by.items():
        vals = [score(result, n, p) for n in names]
        print(f"  {k:20} n={sum(map(p, result['eval'])):3}  " + "  ".join("  -  " if v is None else f"{v:.1%}" for v in vals))
    for plus, minus in (("spec", "none"), ("cases", "none"), ("cases", "rules"), ("rules", "none"), ("cases", "spec"), ("spec_cases", "spec"), ("cases", "cases_1")):
        if plus in names and minus in names:
            print(f"{plus} - {minus}")
            for k, p in by.items():
                if None in (score(result, plus, p), score(result, minus, p)):
                    continue
                d, lo, hi = diff(result, plus, minus, p)
                print(f"    {k:20} {d:+.1%} ({lo:+.1%} to {hi:+.1%})")
    for fmt, log in result["learn"].items():
        print(f"-- {fmt}: " + ", ".join(f"round {r['round']} {r['right_before']}->{r['right_after']}/{r['n']} {'kept' if r['kept'] else 'dropped'}" for r in log))
        print(show_cases(log[-1]["book"]) if fmt == "cases" else show_skillbook(log[-1]["book"]))
    print(f"cost ${result['cost']:.4f}")


def main(step, cap_usd):
    if step.startswith("main"):                              # the main experiment on the test file
        from . import medcalc_main
        return medcalc_main.report() if step == "main-report" else medcalc_main.run(cap_usd or 4.5)
    {"probe": lambda: probe(cap_usd or 1.8), "run": lambda: run(cap_usd or 1.8), "report": report}[step]()
