"""Growth on photos: does the agent learn from expert labels what the published descriptions do not say? (12-28)

Beans went through the pre-check (sb/beans.py). The expert gives a label and no reason, so the generator looks at the photos itself and has to
find what separates the expert's labels. The agent has the published disease descriptions (GUIDE) from the start, while learning too, so that
the Playbook holds what goes beyond them.

Learning: BUILDS builds, each ROUNDS rounds of REVIEW train photos (a third per label). No photo is shared between builds, and none was in the
pre-check. After a round the generator reads the photos that the agent got wrong (at most WRONG) and GOOD photos per label that it got right,
and edits the Playbook. The photos of the round are labeled again; the edit is dropped when fewer are right than before.
Kinds of entries: general (at least two photos) and edge (a look that the descriptions and the general entries do not settle; one is enough).
Measured on the validation and test photos of the data set, 261, never used before; no copy of them was found in the train part.

Conditions, all on the main labeler for images:
  none        label names only
  guide       + published descriptions
  book        + Playbook of this project, started empty
  no_edge     the same Playbook without its edge entries
  cumulative  + Playbook that started with the rules of the project finished before (HealthFC, final rules of the same repeat) and then learned
              from the same photos in the same order; all of its entries are shown

Fixed before the run (mean of the builds, photos redrawn, 95% interval; above 0 = yes, below 0 = it hurts, otherwise not shown). Each question
is answered on its own:
  1. book - guide, all photos                  the agent learns more from expert labels than the published descriptions tell it
  2. book - no_edge, photos that meet an edge  keeping edge cases helps where their condition holds. Which photos meet the condition of an
                                               entry is asked of the labeler after learning, before any answer is seen; it reads only the
                                               conditions. Below MIN_MET photos (both builds together) the question stays open
  3. cumulative - book, all photos             carrying the Playbook of the earlier project along helps
Beside them: guide - none, book - none, the Playbook after each round, the earlier project's rules alone, each label, each build, and the second
labeler with the same Playbooks (it did not take part in learning).

  SB_BUDGET_USD=... ./run_debate_env.sh beans grow [--cap 2]        # paid; writes runs/projects/beans_grow.json
  ./run_debate_env.sh beans grow-report
"""
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import beans as B, cumulate as M, debate, llm
from .common import read_jsonl
from .hfc_book import GEN, MAX_GEN_USD
from .projects import OUT

TAG = "projects/beans_grow"
BUILDS = ("a", "b")
ROUNDS, REVIEW, WRONG, GOOD, MIN_MET = 4, 60, 18, 2, 20
MAIN, SECOND = B.LABELERS
ROOT = B.PHOTOS.parent
KINDS = (("earlier", "From an earlier project (checking health claims against evidence)"), ("general", "General"), ("edge", "Edge cases"))
QUESTIONS = (("more than the published descriptions", "book", "guide", False), ("edge cases help where they apply", "book", "no_edge", True),
             ("carrying the earlier Playbook helps", "cumulative", "book", False))

EDIT = """# Role
You keep the Playbook of an agent that labels photos of bean leaves. What the experts know reaches the agent only through this Playbook. The experts give a label but no reason, so look at the photos yourself and work out what separates the experts' labels.

# What the agent always sees
The task: decide whether the main leaf has angular_leaf_spot, has bean_rust, or is healthy (neither).
{GUIDE}
# Two kinds of entries
- "general": what to look at, and in which order, or what tells two labels apart, beyond the published symptoms above. At least two photos must support it.
- "edge": a look that the published symptoms and the general entries do not settle or get wrong, and the label the experts give it. One photo is enough. "when" says how to recognize the look in a new photo, without naming a label.

# Rules
- Compare each wrong photo with the photos of the same and of the other label. Write down only differences that you can see.
- Be concrete about shape, size, color, borders, number and place of the marks. Do not repeat the published symptoms.
- An entry must help with other plants. Do not describe the background of one photo and do not mention photo numbers.
- Do not repeat an entry. Revise it when a photo shows that it is incomplete or wrong; remove it only when it is wrong. An entry that was right for the photos you now see as right must stay right for them.
- A label can be a mistake of the expert. If nothing visible explains it, write nothing.
- Entries marked "earlier" come from another project that shares this Playbook. Do not remove them because they do not apply here. Revise one only when one wording can serve both projects.

# Output
JSON only: {"edits": [{"op": "add", "kind": "general" | "edge", "when": situation or null, "do": what to look at or decide, "why": the reason you infer or null, "photos": [numbers]} | {"op": "revise", "id": entry id, "when": ..., "do": ..., "why": ..., "photos": [numbers]} | {"op": "remove", "id": entry id}]}

# Current Playbook
{PLAYBOOK}

# Photos of this round
"""
MEETS = """# Task
The photo shows leaves of a common bean plant. Below are descriptions of a look, each with an id. For each one decide whether the main leaf has that look. Say yes only when every part of the description fits.

{LOOKS}

# Required output (JSON)
{"meets": [ids of the descriptions that fit, or an empty list]}"""


########## photos ##########

def choose(files, avoid, seed=7):
    """files: {part: {label: [path]}} -> {"rounds": {build: [[item]]}, "eval": [item]}. Ids do not tell the label."""
    rng = random.Random(seed)
    pools = {c: rng.sample(left, len(left)) for c in B.LABELS for left in [sorted(set(files["train"][c]) - set(avoid))]}
    rounds = {b: [[] for _ in range(ROUNDS)] for b in BUILDS}
    for r in range(ROUNDS):
        for b in BUILDS:
            rounds[b][r] = [{"path": pools[c].pop(), "gold": c} for c in B.LABELS for _ in range(REVIEW // len(B.LABELS))]
            rng.shuffle(rounds[b][r])
    ev = [{"path": p, "gold": c, "part": part} for part in ("validation", "test") for c in B.LABELS for p in sorted(files[part][c])]
    rng.shuffle(ev)
    return {"rounds": rounds, "eval": [{"id": f"e{i:03}", **x} for i, x in enumerate(ev)]}


def prepare():
    files = {part: {c: [str(p.relative_to(ROOT)) for p in (ROOT / part / c).glob("*.jpg")] for c in B.LABELS} for part in ("train", "validation", "test")}
    seen = B.choose({c: [p.split("/", 1)[1] for p in files["train"][c]] for c in B.LABELS})
    return choose(files, [f"train/{x['path']}" for x in seen])


def earlier(build):
    """The final rules of the text project, as the first entries of the cumulative Playbook."""
    rules = json.loads((OUT / "cumulate.json").read_text())["repeats"][build]["alone"]["healthfc"]["rules"]
    return [{"rid": f"H{i}", "kind": "earlier", "when": None, "do": r["text"], "why": None} for i, r in enumerate(rules, 1)]


########## Playbook ##########

def entry(e):
    return (f"When {e['when']}: " if e["when"] else "") + e["do"] + (f" (Why: {e['why']})" if e["why"] else "")


def view(book, kinds=KINDS):
    """The Playbook as the labeler reads it."""
    parts = [f"## {title}\n" + "\n".join(f"- {entry(e)}" for e in es) for kind, title in kinds if (es := [e for e in book if e["kind"] == kind])]
    return "# Playbook\nWhat earlier work with experts taught. Follow it where it applies.\n\n" + "\n\n".join(parts) if parts else ""


def show(book):
    return "\n".join(f"[{e['rid']}] ({e['kind']}) {entry(e)}" for e in book) or "(empty)"


def without_edge(book):
    return [e for e in book if e["kind"] != "edge"]


def apply(book, edits):
    """-> (entries, notes about edits that were left out)"""
    out, notes = [dict(e) for e in book], []
    by = {e["rid"]: e for e in out}
    nxt = max([int(e["rid"][1:]) for e in out if e["rid"][0] == "K"] + [0]) + 1
    clean = lambda v: " ".join(str(v).split()) if v else None
    for e in edits:
        op, do, old = e.get("op"), clean(e.get("do")), by.get(e.get("id"))
        if op == "remove" and old and old["kind"] != "earlier":
            out.remove(by.pop(old["rid"]))
        elif op == "revise" and old and do and (old["kind"] != "edge" or clean(e.get("when"))):
            old.update(when=clean(e.get("when")), do=do, why=clean(e.get("why")))
        elif op == "add" and do and (e.get("kind") == "general" and len(set(e.get("photos") or e.get("words") or e.get("clips") or [])) >= 2 or e.get("kind") == "edge" and clean(e.get("when"))):
            new = {"rid": f"K{nxt}", "kind": e["kind"], "when": clean(e.get("when")), "do": do, "why": clean(e.get("why"))}
            by[new["rid"]] = new
            out.append(new)
            nxt += 1
        else:
            notes.append(f"skipped {op} {e.get('kind') or e.get('id')}")
    return out, notes


def lesson(book, items, answers, read, seed):
    """What the generator reads: the wrong photos, and some right ones of each label. None when nothing is wrong."""
    rng, rows = random.Random(seed), list(zip(items, answers))
    wrong = [r for r in rows if r[1]["label"] != r[0]["gold"]]
    if not wrong:
        return None
    wrong = rng.sample(wrong, min(WRONG, len(wrong)))
    good = [r for c in B.LABELS for some in [[r for r in rows if r[1]["label"] == r[0]["gold"] == c]] for r in rng.sample(some, min(GOOD, len(some)))]
    content = [{"type": "text", "text": EDIT.replace("{GUIDE}", B.GUIDE).replace("{PLAYBOOK}", show(book))}]
    for n, (x, a) in enumerate(wrong + good, 1):
        content += [{"type": "text", "text": f"Photo {n} ({'WRONG' if n <= len(wrong) else 'right'}). Expert: {x['gold']}. Agent: {a['label']}. "
                                             f"Agent's reason: {a['reason'][:400]}"}, B.picture(read(x))]
    return [{"role": "user", "content": content}]


def learn(start, rounds, label, generate, teach, name, say=print):
    """label(items, book, name) -> answers; teach(book, items, answers, round) -> what the generator reads. -> [the Playbook after each round, with what happened]"""
    book, log = start, []
    count = lambda items, answers: sum(a["label"] == x["gold"] for x, a in zip(items, answers))
    for n, items in enumerate(rounds, 1):
        before = label(items, book, f"{name}/{n}")
        ask = teach(book, items, before, n)
        new, notes = apply(book, generate(ask, f"{name}/{n}")) if ask else (book, ["nothing wrong"])
        after = label(items, new, f"{name}/{n}after") if new != book else before
        ok = count(items, after) >= count(items, before)
        log.append({"round": n, "right_before": count(items, before), "right_after": count(items, after), "n": len(items), "kept": ok, "notes": notes,
                    "tried": new, "book": new if ok else book})
        book = log[-1]["book"]
        say(f"[{name} round {n}] {log[-1]['right_before']} -> {log[-1]['right_after']} of {len(items)}, {'kept' if ok else 'dropped'}, "
            f"{dict(Counter(e['kind'] for e in book))}")
    return log


def parse_meets(raw, ids):
    try:
        got = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])["meets"]
        return [i for i in ids if i in got]
    except (ValueError, KeyError, TypeError):
        return []


########## run ##########

class Agent:
    tag = TAG

    def __init__(self, cap):
        self.cap = cap

    def read(self, x):
        return (ROOT / x["path"]).read_bytes()

    def each(self, items, tag, message, parse, empty, key=MAIN, by_item=False):
        """by_item: parse(item) gives the parser, for answers that can only be read beside the item"""
        ask = debate.caller(self.cap, f"{self.tag}/{tag}", [], tries=4)

        def one(x):
            try:
                return (parse(x) if by_item else parse)(ask(key, "label", message(x)))
            except llm.LLMError as e:
                print("  no answer:", str(e)[:120], flush=True)
                return empty
        with ThreadPoolExecutor(16) as ex:
            return list(ex.map(one, items))

    def label(self, items, book, tag, guide=True, key=MAIN):
        return self.each(items, tag, lambda x: B.message(self.read(x), guide, view(book)), B.parse, {"label": None, "reason": ""}, key)

    def meets(self, items, book, tag):
        """For each photo the edge entries whose condition it meets."""
        edges = [e for e in book if e["kind"] == "edge"]
        if not edges:
            return [[] for _ in items]
        text = MEETS.replace("{LOOKS}", "\n".join(f"[{e['rid']}] {e['when']}" for e in edges))
        return self.each(items, tag, lambda x: [{"role": "user", "content": [B.picture(self.read(x)), {"type": "text", "text": text}]}],
                         lambda raw: parse_meets(raw, [e["rid"] for e in edges]), [])

    def generate(self, messages, name):
        for n in range(2):                                   # a reply without usable JSON is asked once more
            with self.cap.hold(MAX_GEN_USD):
                raw, _ = llm.chat(messages, {**GEN, **({"user": "retry"} if n else {})}, f"{self.tag}/gen/{name}", retries=1)
            try:
                edits = llm.parse_json(raw).get("edits")
                if isinstance(edits, list):
                    return [e for e in edits if isinstance(e, dict)]
            except (ValueError, AttributeError):
                pass
        raise llm.LLMError("the generator gave no edits")


def experiment(agent, rounds, ev, earlier, teach, out, base, steps, second):
    """Learning and every condition, in the order in which a cap may cut them off. base: the name for the second labeler without a Playbook;
    steps: (condition without a Playbook, arguments of agent.label), the first ones before the Playbook is measured."""
    result = {"eval": ev, "learn": {}, "meets": {}, "answers": {}}

    def save():
        result["cost"] = agent.cap.used()
        (OUT / out).write_text(json.dumps(result, ensure_ascii=False))

    def grow(name, start):
        with ThreadPoolExecutor(len(BUILDS)) as ex:
            logs = ex.map(lambda b: learn(start(b), rounds[b], agent.label, agent.generate, teach, f"{name}/{b}", lambda s: print(s, flush=True)), BUILDS)
            result["learn"][name] = dict(zip(BUILDS, logs))
        save()

    def measure(name, book=None, **how):
        """book: function of the build, or None for a condition that is the same for both"""
        for b in BUILDS if book else ("",):
            k = f"{name}/{b}" if b else name
            got = result["answers"][k] = agent.label(ev, book(b) if b else [], f"eval/{k}", **how)
            print(f"[{k}] {sum(a['label'] == x['gold'] for x, a in zip(ev, got))} right of {len(ev)}, spent ${agent.cap.used():.3f}", flush=True)
            save()
    last = lambda name: lambda b: result["learn"][name][b][-1]["book"]
    try:
        grow("book", lambda b: [])
        for b in BUILDS:
            result["meets"][b] = agent.meets(ev, last("book")(b), f"meets/{b}")
            print(f"[meets/{b}] {sum(map(bool, result['meets'][b]))} items meet an edge condition", flush=True)
        save()
        measure(steps[0][0], **steps[0][1])
        measure("book", last("book"))
        measure("no_edge", lambda b: without_edge(last("book")(b)))
        measure(steps[1][0], **steps[1][1])
        grow("cumulative", earlier)
        measure("cumulative", last("cumulative"))
        measure("earlier", earlier)
        measure(f"second_{base}", key=second)
        measure("second_book", last("book"), key=second)
        for r in range(1, len(rounds[BUILDS[0]])):
            measure(f"round{r}", lambda b: result["learn"]["book"][b][r - 1]["book"])
    except debate.CapReached as e:
        print("stopped:", e)
    save()


def run(cap_usd):
    data = prepare()
    agent = Agent(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))
    experiment(agent, data["rounds"], data["eval"], earlier, lambda book, items, got, n: lesson(book, items, got, agent.read, n), "beans_grow.json",
               base="guide", steps=(("guide", {}), ("none", {"guide": False})), second=SECOND)
    print(f"cost ${agent.cap.used():.4f} of ${cap_usd}")


########## report ##########

def answers(result, name, b):
    return result["answers"].get(f"{name}/{b}", result["answers"].get(name))


def rows(result, plus, minus, pick, b):
    return [{"group": x.get("group", x["id"]), "d": (p["label"] == x["gold"]) - (m["label"] == x["gold"])}
            for i, (x, p, m) in enumerate(zip(result["eval"], answers(result, plus, b), answers(result, minus, b))) if pick(i, x, b)]


def diff(result, plus, minus, pick=lambda i, x, b: True, builds=BUILDS):
    """-> (difference, low, high, photos counted): mean of the builds, photos redrawn. A build without a photo to count is left out."""
    pairs = [{"project": "", "repeat": b, "order": "", "rows": r} for b in builds if (r := rows(result, plus, minus, pick, b))]
    if not pairs:
        return None
    return (sum(sum(r["d"] for r in p["rows"]) / len(p["rows"]) for p in pairs) / len(pairs), *M.interval(pairs), sum(len(p["rows"]) for p in pairs))


def score(result, name, pick=lambda i, x, b: True):
    vals = []
    for b in BUILDS:
        hit = [a["label"] == x["gold"] for i, (x, a) in enumerate(zip(result["eval"], answers(result, name, b))) if pick(i, x, b)]
        vals += [sum(hit) / len(hit)] if hit else []
    return sum(vals) / len(vals) if vals else None


def verdict(lo, hi, n, edge=False):
    if edge and n < MIN_MET:
        return "too few photos"
    return "yes" if lo > 0 else "it hurts" if hi < 0 else "not shown"


def table(result, picks):
    names = list(dict.fromkeys(k.split("/")[0] for k in result["answers"]))
    cell = lambda v: "-" if v is None else f"{v:.1%}"
    print(f"{'':20}" + "  ".join(names))
    for k, p in picks.items():
        print(f"{k:20}" + "  ".join(cell(score(result, n, p)) for n in names))


def compare(result, questions, beside):
    names = {k.split("/")[0] for k in result["answers"]}
    met, every = lambda i, x, b: bool(result["meets"][b][i]), lambda i, x, b: True
    for title, plus, minus, edge in questions:
        if plus in names and minus in names and (t := diff(result, plus, minus, met if edge else every)):
            d, lo, hi, n = t
            print(f"== {title}: {plus} - {minus} {d:+.1%} ({lo:+.1%} to {hi:+.1%}), {n} answers -> {verdict(lo, hi, n, edge)}")
            for b in BUILDS:
                if one := diff(result, plus, minus, met if edge else every, (b,)):
                    print(f"     build {b}: {one[0]:+.1%} ({one[1]:+.1%} to {one[2]:+.1%}), {one[3]} items")
    print("beside them")
    for plus, minus in beside:
        if plus in names and minus in names:
            d, lo, hi, _ = diff(result, plus, minus)
            print(f"  {plus} - {minus}: {d:+.1%} ({lo:+.1%} to {hi:+.1%})")


def books(result):
    for name, logs in result["learn"].items():
        for b, log in logs.items():
            print(f"-- {name} {b}: " + ", ".join(f"round {r['round']} {r['right_before']}->{r['right_after']}/{r['n']} {'kept' if r['kept'] else 'dropped'}"
                                                 for r in log))
            print(show(log[-1]["book"]))
            if name == "book" and b in result["meets"]:
                print("   items that meet it:", dict(Counter(i for m in result["meets"][b] for i in m)))
    print(f"cost ${result['cost']:.4f}")


def report():
    result = json.loads((OUT / "beans_grow.json").read_text())
    met = lambda i, x, b: bool(result["meets"][b][i])
    table(result, {"all": lambda i, x, b: True, **{c: lambda i, x, b, c=c: x["gold"] == c for c in B.LABELS}, "meets an edge": met,
                   "meets none": lambda i, x, b: not met(i, x, b), "validation": lambda i, x, b: x["part"] == "validation", "test": lambda i, x, b: x["part"] == "test"})
    compare(result, QUESTIONS, (("guide", "none"), ("book", "none"), ("no_edge", "guide"), ("book", "no_edge"), ("cumulative", "guide"), ("earlier", "guide"),
                                ("second_book", "second_guide"), *((f"round{r}", "guide") for r in range(1, ROUNDS))))
    for n in dict.fromkeys(k.split("/")[0] for k in result["answers"]):
        mix = Counter((x["gold"], a["label"]) for b in BUILDS for x, a in zip(result["eval"], answers(result, n, b)) if a["label"] != x["gold"])
        print(f"  mix-ups {n} (both builds): " + ", ".join(f"{g} -> {a} {c}" for (g, a), c in mix.most_common()))
    books(result)
