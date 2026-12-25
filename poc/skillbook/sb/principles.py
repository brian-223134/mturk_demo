"""Rules rewritten as label-free principles: does the next project start better with them? (12-25)

Carried rules did not help, not even between two projects that check health claims (sb/similar.py). 21 of their 24 rules name a label of
their own project. Here the generator turns the final per-project Playbook of one project into a few principles that name no label of any
project; it sees the rules and the instructions of the source project and nothing of the next one. The next project is labeled with the
principles before any of its own labels are used. Nothing is learned there.

Sources: the four per-project Playbooks of sb/similar.py (HealthFC, PubHealth, two builds each); each is tried on the other project.
Measured items: the 360 learning items of the other project (both repeats). The source Playbooks never saw them, and the items kept for
evaluation stay untouched.

Fixed before the run (articles / claims redrawn, the two projects weighted equally, both builds):
  principles minus no Playbook   95% interval above 0 = "starts better", then the three-round comparison is worth repeating;
                                 below 0 = "starts worse"; otherwise "no difference shown", and carrying stops here
For reference, if the cap allows: the rules as they are, on the same items.

  SB_BUDGET_USD=... ./run_debate_env.sh principles run [--cap 1.0]     # paid; needs runs/projects/similar.json; writes principles.json
  ./run_debate_env.sh principles report
"""
import json
import re

from . import cumulate as M, debate, llm, similar
from .common import read_jsonl
from .ext_book import show_skillbook
from .hfc_book import GEN, MAX_GEN_USD
from .projects import OUT

TAG = "projects/principles"
OTHER = {"healthfc": "pubhealth", "pubhealth": "healthfc"}
LABELS = re.compile(r"\b(supported|refuted?|not enough information|true|false|mixture|unproven|label(s|ed)?)\b", re.I)
MOST = 6
PROMPT = """# Role
A lab runs many annotation projects. Below are the rules that annotators learned from expert labels in one project. Extract what would also help annotators of another project that judges a statement against a text, with other labels, sources and topics.

# Rules
- Write at most {MOST} principles, each one or two sentences, most useful first.
- A principle says how to read the statement and the text: what to look for, what is easily confused, what an expert does not count. It must be usable without knowing this project.
- Do not name a verdict or label of any project. In particular, do not use these words: supported, refute, refuted, not enough information, true, false, mixture, unproven, label. Describe the relation between statement and text instead.
- Leave out anything that only makes sense for this project's label set, source or format. Do not invent advice that the rules do not contain.

# Output
JSON only: {"principles": [{"text": "...", "from": ["R1"]}]}

# Instructions of the project the rules come from
{INSTRUCTIONS}

# Rules learned in that project
{RULES}
"""


def split_clean(principles):
    """-> (principles that name no label, the others)"""
    texts = [" ".join(str(p.get("text") or "").split()) for p in principles]
    return [t for t in texts if t and not LABELS.search(t)][:MOST], [t for t in texts if LABELS.search(t)]


def distill(ask, instructions, rules):
    """Principles that name a label are sent back once; what still names one is dropped."""
    prompt = PROMPT.replace("{MOST}", str(MOST)).replace("{INSTRUCTIONS}", instructions).replace("{RULES}", show_skillbook(rules))
    good, bad = split_clean(ask(prompt, "1"))
    if bad:
        again = prompt + "\n# Your last answer used forbidden words in these principles. Write all principles again without them.\n" + "\n".join(f"- {t}" for t in bad)
        good, bad = split_clean(ask(again, "2"))
    return [{"rid": f"R{i}", "text": f"(general, from earlier projects) {t}"} for i, t in enumerate(good, 1)], bad


class PrincipleCalls(similar.SimilarCalls):
    tag = TAG

    def principles(self, source, rep):
        def ask(prompt, n):
            (OUT / f"prompt_principles_{source}_{rep}_{n}.md").write_text(prompt, encoding="utf-8")
            with self.cap.hold(MAX_GEN_USD):
                raw, _ = llm.chat([{"role": "user", "content": prompt}], GEN, f"{TAG}/gen/{source}/{rep}/{n}", retries=1)
            return llm.parse_json(raw)["principles"]
        return ask


def run(cap_usd):
    before = sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))
    calls, data, books = PrincipleCalls(debate.Cap(cap_usd, before=before)), similar.load(), json.loads((OUT / "similar.json").read_text())["repeats"]
    items = {t: [x for r in M.REPEATS for chunk in data[t][1][r][0] for x in chunk] for t in OTHER}
    result = {"items": {t: [{k: x[k] for k in ("id", "group", "gold")} for x in xs] for t, xs in items.items()}, "none": {}, "principles": {}, "rules": {}}

    def save():
        result["cost"] = calls.cap.used()
        (OUT / "principles.json").write_text(json.dumps(result, ensure_ascii=False))
    for source, target in OTHER.items():
        for rep in M.REPEATS:
            rules, dropped = distill(calls.principles(source, rep), data[source][0].instr, books[rep]["alone"][source]["rules"])
            result["principles"].setdefault(target, {})[rep] = {"rules": rules, "dropped": dropped}
            print(f"[{source} {rep}] {len(rules)} principles, {len(dropped)} dropped, spent ${calls.cap.used():.3f}", flush=True)
    for target in OTHER:
        result["none"][target] = calls.label(data[target][0], items[target], [], "none")
    save()
    at = calls.cap.used()
    for target in OTHER:
        for rep, one in result["principles"][target].items():
            one["labels"] = calls.label(data[target][0], items[target], one["rules"], f"principles/{rep}")
            save()
    spent = calls.cap.used() - at
    if cap_usd - calls.cap.used() >= 1.4 * spent + 0.08:                                # the rules are longer; 0.08: open calls
        for source, target in OTHER.items():
            result["rules"][target] = {rep: {"labels": calls.label(data[target][0], items[target], M.view(books[rep]["alone"][source]["rules"]),
                                                                   f"rules/{rep}")} for rep in M.REPEATS}
        save()
    else:
        print(f"rules as they are: not run, ${cap_usd - calls.cap.used():.2f} left")
    print(f"cost ${calls.cap.used():.4f} of ${cap_usd}")


########## report ##########

def pairs(result, plus, minus="none"):
    out = []
    for target, items in result["items"].items():
        for rep in M.REPEATS:
            side = lambda k: result["none"][target] if k == "none" else result[k][target][rep]["labels"]
            a, b = (M.values(items, side(k), False) for k in (plus, minus))
            out.append({"project": target, "repeat": rep, "order": "", "rows": [{"group": x["group"], "id": x["id"], "d": p - q} for x, p, q in zip(items, a, b)],
                        "plus": sum(a) / len(a), "minus": sum(b) / len(b)})
    return out


def verdict(lo, hi):
    return "starts better" if lo > 0 else "starts worse" if hi < 0 else "no difference shown"


def report():
    result = json.loads((OUT / "principles.json").read_text())
    comp = {"principles - none": pairs(result, "principles")}
    if result["rules"]:
        comp.update({"rules - none": pairs(result, "rules"), "principles - rules": pairs(result, "principles", "rules")})
    lo, hi = M.interval(comp["principles - none"])
    print("fixed criterion, principles minus no Playbook:", verdict(lo, hi))
    M.show(comp)
    for target, by in result["principles"].items():
        for rep, one in by.items():
            changed = [(a, b, x["gold"]) for a, b, x in zip(result["none"][target], one["labels"], result["items"][target]) if a != b]
            print(f"-- for {target}, build {rep}: {len(changed)} labels change, fixed {sum(b == g for _, b, g in changed)}, broken {sum(a == g for a, _, g in changed)}, "
                  f"{one['labels'].count(None)} without a label, {len(one['dropped'])} principles dropped")
            for r in one["rules"]:
                print("  ", r["rid"], r["text"])
    print(f"cost ${result['cost']:.4f}")


def main(step, cap_usd):
    {"run": lambda: run(cap_usd), "report": report}[step]()
