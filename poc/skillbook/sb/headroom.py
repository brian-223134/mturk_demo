"""Where could knowledge show that is not in the book? Check of two candidate tasks before another main experiment (12-25)

In the main experiment on clinical calculations the published code alone gave 85%, and few of the remaining errors needed judgment, so a
Playbook could not show more than the book. This check asks of two tasks, on train items only, whether there is room for such knowledge:
  scores  8 clinical scores that no experiment has learned (medical history and symptoms have to be judged from the note). The agent has the
          published code of the calculator. SCORE_ITEMS items per calculator, numeric answer
  notes   MEDEC: a clinical note has one wrong sentence or none. The agent names the sentence and writes the corrected one. NOTE_ITEMS items

Fixed before the run. A task is worth a main experiment when all three hold:
  room         the agent is right on at most ROOM of the items
  judgment     at least half of its wrong answers part from the expert on how a finding is read, not on arithmetic or copying (read by hand)
  comes back   at least half of what it got wrong comes back with other items: scores, the same criterion of a calculator is misread in two or
               more items (read by hand); notes, the words that the expert put in come back as the correction of another train note (counted)
Notes are right when the named sentence is the expert's (or both say that nothing is wrong). Whether the correction is the expert's is counted
by words, which is a lower bound: another wording of the same correction is missed.

Found after the run: the values in the calculators' train file were read from the notes by GPT-4 and, unlike those of the test file, not checked
by hand (arXiv 2406.12036, appendix A and C). A Playbook learned from the train file holds the data set's working, not an expert's reading.

  SB_BUDGET_USD=... ./run_debate_env.sh headroom run [--cap 0.5]            # paid; writes runs/projects/headroom.json
  ./run_debate_env.sh headroom report
"""
import csv
import json
import random
import re
from collections import Counter, defaultdict

from . import debate, llm, medcalc as K
from .common import PRIMARY, ROOT, read_jsonl
from .projects import OUT

TAG = "projects/headroom"
SCORE_ITEMS, NOTE_ITEMS, ROOM = 10, 100, 0.80
MIN_TRAIN = 40
NOTES = ROOT / "ext_data" / "raw" / "medec" / "train.csv"
NOTE_PROMPT = """# Task
Below is a clinical note, one numbered sentence per line. Either everything in it is medically consistent, or exactly one sentence contains a medical error (a diagnosis, a cause, a treatment or a management step that does not fit the rest of the note). Find the sentence and correct it.

# Clinical note
{NOTE}

# Required output (JSON)
{"reason": "at most 80 words", "sentence": number of the wrong sentence, or -1 if nothing is wrong, "corrected": "the whole corrected sentence, or an empty string"}"""


########## items ##########

def score_items(train, test, avoid, learned, seed=2):
    """The scores that were never learned, with enough train items; no note shared with the test file or with `avoid`."""
    rng, used, out = random.Random(seed), set(avoid) | {x["group"] for v in test.values() for x in v}, []
    for c in sorted(train):
        if c in learned or c not in test or not train[c][0]["score"] or len(train[c]) < MIN_TRAIN:
            continue
        free, got = [x for x in train[c] if not x["typo"] and x["group"] not in used], {}
        for x in rng.sample(free, len(free)):
            if len(got) < SCORE_ITEMS:
                got.setdefault(x["group"], x)
        used |= set(got)
        out += got.values()
    return out


def load_notes(path=NOTES):
    csv.field_size_limit(10 ** 9)
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{"id": r["Text ID"], "sentences": r["Sentences"].strip(), "type": r["Error Type"], "gold": int(r["Error Sentence ID"]) if r["Error Flag"] == "1" else -1,
                 "error": r["Error Sentence"], "corrected": r["Corrected Sentence"]} for r in csv.DictReader(f) if r["Error Flag"] in ("0", "1")]


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def put_in(note):
    """The words that the expert put into the sentence, in order."""
    had = set(words(note["error"]))
    return tuple(w for w in words(note["corrected"]) if w not in had)


def same_fix(note, corrected):
    new = put_in(note)
    return bool(new) and set(new) <= set(words(corrected or ""))


def comes_back(note, notes):
    """Is the same correction made in another note?"""
    return bool(put_in(note)) and any(n["id"] != note["id"] and put_in(n) == put_in(note) for n in notes)


########## run ##########

def parse_note(raw):
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        return {"reason": str(obj.get("reason") or ""), "sentence": int(obj["sentence"]), "corrected": str(obj.get("corrected") or "")}
    except (ValueError, KeyError, TypeError):
        m = re.search(r'"sentence"\s*:\s*"?(-?\d+)', raw)
        return {"reason": raw[:300], "sentence": int(m.group(1)) if m else None, "corrected": ""}


def run(cap_usd):
    train, test = K.load(), K.load(K.DATA / "test.csv")
    pilot = K.split(train, {c: K.spec(c) for c in train})
    avoid = {x["group"] for r in pilot["rounds"] for x in r} | {x["group"] for x in pilot["eval"]}
    scores = score_items(train, test, avoid, pilot["learned"])
    notes = random.Random(2).sample(load_notes(), NOTE_ITEMS)
    cap = debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/")))
    agent = K.Agent(cap, {c: K.spec(c) for c in {x["calc"] for x in scores}}, TAG)
    result = {"scores": [], "notes": []}

    def save():
        result["cost"] = cap.used()
        (OUT / "headroom.json").write_text(json.dumps(result, ensure_ascii=False))

    def ask_note(x):
        ask = debate.caller(cap, f"{TAG}/notes", [], tries=4, usd=K.MAX_CALL_USD)
        try:
            return parse_note(ask(PRIMARY, "answer", [{"role": "user", "content": NOTE_PROMPT.replace("{NOTE}", x["sentences"])}]))
        except llm.LLMError as e:
            print("  no answer:", x["id"], str(e)[:100], flush=True)
            return {"reason": "", "sentence": None, "corrected": ""}
    try:
        with K.ThreadPoolExecutor(24) as ex:
            result["notes"] = [{**x, "answer": a} for x, a in zip(notes, ex.map(ask_note, notes))]
        save()
        result["scores"] = [{**{k: x[k] for k in ("id", "calc", "gold", "low", "high", "solution", "note")}, "answer": a}
                            for x, a in zip(scores, agent.answer(scores, tag="scores", with_spec=True))]
    except debate.CapReached as e:
        print("stopped:", e)
    save()
    print(f"cost ${cap.used():.4f} of ${cap_usd}")


########## report ##########

def report(show=False):
    result = json.loads((OUT / "headroom.json").read_text())
    by = defaultdict(list)
    for x in result["scores"]:
        by[x["calc"]].append(K.right(x, x["answer"]["answer"]))
    hits = [h for v in by.values() for h in v]
    if hits:
        print(f"scores: {sum(hits)} of {len(hits)} right ({sum(hits) / len(hits):.1%}), room {'yes' if sum(hits) / len(hits) <= ROOM else 'no'}")
        for c, v in sorted(by.items(), key=lambda kv: sum(kv[1])):
            print(f"  {c[:52]:52} {sum(v)}/{len(v)}")
    notes = result["notes"]
    if notes:
        got = [x["answer"]["sentence"] == x["gold"] for x in notes]
        wrong = [x for x, g in zip(notes, got) if not g]
        bad = [x for x in notes if x["gold"] != -1]
        found = [x for x in bad if x["answer"]["sentence"] == x["gold"]]
        everything = load_notes()
        back = [comes_back(x, everything) for x in wrong if x["gold"] != -1]
        print(f"notes: {sum(got)} of {len(got)} right ({sum(got) / len(got):.1%}), room {'yes' if sum(got) / len(got) <= ROOM else 'no'}")
        print(f"  notes with an error: sentence found {len(found)}/{len(bad)}, corrected like the expert {sum(same_fix(x, x['answer']['corrected']) for x in found)}/{len(found)}")
        print(f"  notes without an error: left alone {sum(x['answer']['sentence'] == -1 for x in notes if x['gold'] == -1)}/{len(notes) - len(bad)}")
        print(f"  missed errors by type {dict(Counter(x['type'] for x in wrong if x['gold'] != -1))}")
        print(f"  comes back: {sum(back)}/{len(back)} of the missed corrections are made in another train note")
        errors = [x for x in everything if x["gold"] != -1]
        kinds = Counter(put_in(x) for x in errors)
        print(f"  all train notes with an error: {sum(kinds[put_in(x)] > 1 for x in errors)} of {len(errors)} corrections come back")
    print(f"cost ${result['cost']:.4f}")
