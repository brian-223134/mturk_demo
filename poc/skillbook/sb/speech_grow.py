"""Growth on audio: does the agent learn from the experts' marks to find wrong sounds? (12-28)

speechocean762 passed the recheck (sb/speech.py). The expert gives which sound is wrong, how many of the five experts say so, and which sound they
heard instead. The generator reads this as text beside the agent's answers; it does not hear the recordings.
In both checks the published findings made the main labeler worse (fixed 14 and 4, broke 20 and 24). So the agent starts from the recording alone:
learning with the findings would count undoing their harm as growth.

Learning: BUILDS builds, each ROUNDS rounds of LEARN pairs from the train part (a word with a wrong sound and the same word read right by someone
else). No item is shared between builds; recordings of the two checks can be among them. After a round the generator reads every wrong answer and
GOOD right ones of each kind and edits the Playbook; the round is labeled again, and an edit that lowers the number of right answers is dropped.
Kinds of entries as for Beans: general (at least two words) and edge (a situation; one word is enough).
Measured on the test part, never used before: other speakers, at most SPREAD wrong words per speaker and per word. Right = names the wrong sound, or 0.

Conditions, all on the main labeler for audio:
  none        the recording and the task
  guide       + published findings
  book        + Playbook of this project, started empty
  no_edge     the same Playbook without its edge entries
  cumulative  + Playbook that started with the final cumulative Playbook of the project before (HealthFC, then Beans; same build)
  earlier     + that Playbook of the earlier projects alone: rules that have nothing to do with sounds

Fixed before the run (mean of the builds; the speakers of the wrong words redrawn, each with their pairs; 95% interval; above 0 = yes, below 0 =
it hurts, otherwise not shown). Each question is answered on its own:
  1. book - none, all words                    knowledge from the experts builds up and helps with new speakers
  2. book - earlier, all words                 it is what the rules say, not that there are rules
  3. book - no_edge, words that meet an edge   as for Beans, asked of the labeler before any answer is seen; open below beans_grow.MIN_MET
  4. cumulative - book, all words              carrying the earlier Playbook along helps
Beside them: guide, the Playbook after each round, wrong words found and right words accused, sounds replaced or left out, and the second
labeler with the same Playbooks. More accusations alone cannot raise the score: half of the words are right.

  SB_BUDGET_USD=... ./run_debate_env.sh speech grow [--cap 1.5]          # paid, with the recheck in the same cap; writes runs/projects/speech_grow.json
  ./run_debate_env.sh speech grow-report
"""
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import beans_grow as G, debate, llm, speech as P
from .common import read_jsonl
from .projects import OUT

TAG = P.GROW_TAG
BUILDS = G.BUILDS
ROUNDS, LEARN, GOOD, SPREAD = 4, 24, 6, 8
MAIN, SECOND = P.LABELERS[:2] if len(P.LABELERS) > 1 else ("", "")
KINDS = (("earlier", "From earlier projects (checking health claims against evidence; diseases in photos of bean leaves)"), *G.KINDS[1:])
QUESTIONS = (("the Playbook helps", "book", "none", False), ("more than unrelated rules", "book", "earlier", False),
             ("edge cases help where they apply", "book", "no_edge", True), ("carrying the earlier Playbook helps", "cumulative", "book", False))

EDIT = """# Role
You keep the Playbook of an agent that listens to recordings and finds mispronounced sounds. What the experts know reaches the agent only through this Playbook. You do not hear the recordings: you read what the experts marked and what the agent answered.

# What the agent always sees
The recording of a sentence read by a Mandarin speaker, the sentence, one word of it with its sounds numbered (ARPAbet), and the task: which one sound is pronounced as another sound or left out, or 0 if none is. A sound that is right but has a heavy accent is not wrong. In about half of the words nothing is wrong.

# Two kinds of entries
- "general": what to listen for, and in which order, or what separates a wrong sound from an accepted one. At least two words must support it.
- "edge": a situation that the general entries do not settle or get wrong, and what the experts decide there. One word is enough. "when" says how to recognize the situation in a new recording, without giving the answer.

# Rules
- Work out why the agent was wrong: what it should have listened for, or what it should have accepted. The same words read right are there so that you can see what the experts accept.
- An entry must help with other words and other speakers. Name sounds and positions rather than single words, sentences or word numbers.
- Do not tell the agent to answer "wrong" or 0 more often in general; say what must be heard for it.
- Do not repeat an entry. Revise it when a word shows that it is incomplete or wrong; remove it only when it is wrong. An entry that was right for the words you now see as right must stay right for them.
- A mark can be a mistake of the experts. If nothing explains it, write nothing.
- Entries marked "earlier" come from other projects that share this Playbook. Do not remove them because they do not apply here. Revise one only when one wording can serve all projects.

# Output
JSON only: {"edits": [{"op": "add", "kind": "general" | "edge", "when": situation or null, "do": what to listen for or decide, "why": the reason you infer or null, "words": [numbers]} | {"op": "revise", "id": entry id, "when": ..., "do": ..., "why": ..., "words": [numbers]} | {"op": "remove", "id": entry id}]}

# Current Playbook
{PLAYBOOK}

# Words of this round
{WORDS}"""
MEETS = """# Task
A Mandarin speaker reads an English sentence; you hear the recording. Below are descriptions of a situation, each with an id. For each one decide whether it holds for one word of the recording. Say yes only when every part of the description fits.
Sentence: {SENTENCE}
Word: {WORD}
Sounds of the word (ARPAbet): {SOUNDS}

{LOOKS}

# Required output (JSON)
{"meets": [ids of the descriptions that fit, or an empty list]}"""


########## words ##########

def marks(x, details, heard):
    """What the experts say about an item: votes for the wrong sound and the sound they heard instead."""
    if not x["gold"]:
        return {"votes": 0, "heard": None}
    pick = lambda ws: [w for w in ws if w["text"] == x["word"]][x["nth"][0] - 1]
    said = [m["pronounced-phone"] for m in pick(heard[x["utt"]]["words"]).get("mispronunciations", []) if m["index"] == x["gold"] - 1]
    return {"votes": P.votes(pick(details[x["utt"]]["words"]))[0][x["gold"] - 1], "heard": said[0] if said else None}


def split(items):
    """Pairs dealt to builds and rounds, each round mixed. -> {build: [[item]]}"""
    pairs = {}
    for x in items:
        pairs.setdefault(x["pair"], []).append(x)
    order, rounds, rng = list(pairs.values()), {b: [] for b in BUILDS}, random.Random(7)
    assert len(order) >= len(BUILDS) * ROUNDS * LEARN, "too few pairs"
    for _ in range(ROUNDS):
        for b in BUILDS:
            some = [x for pair in (order.pop() for _ in range(LEARN)) for x in pair]
            rng.shuffle(some)
            rounds[b].append(some)
    return rounds


def prepare():
    details = json.loads((P.DATA / "resource" / "scores-detail.json").read_text())
    heard = json.loads((P.DATA.parent / "github" / "scores.json").read_text())
    learn = P.choose(*P.load("train"), pairs=len(BUILDS) * ROUNDS * LEARN, seed=11, most=SPREAD)
    ev = P.choose(*P.load("test"), pairs=10 ** 4, seed=11, most=SPREAD)
    group = {x["pair"]: x["speaker"] for x in ev if x["gold"]}
    return {"rounds": split([{**x, **marks(x, details, heard)} for x in learn]), "eval": [{**x, **marks(x, details, heard), "group": group[x["pair"]]} for x in ev]}


########## Playbook ##########

def expert(x):
    if not x["gold"]:
        return "nothing is wrong"
    how = {None: "", "<unk>": ", heard as an unclear sound", "<DEL>": ", left out"}.get(x["heard"], f", heard as {x['heard']}")
    return f"sound {x['gold']} ({x['sounds'][x['gold'] - 1]}) is wrong{how} ({x['votes']} of 5 experts)"


def lesson(book, items, answers, seed):
    """What the generator reads: every wrong answer and some right ones of each kind. None when nothing is wrong."""
    rng, rows = random.Random(seed), list(zip(items, answers))
    wrong = [r for r in rows if r[1]["label"] != r[0]["gold"]]
    if not wrong:
        return None
    good = [r for kind in (True, False) for some in [[r for r in rows if r[1]["label"] == r[0]["gold"] and (r[0]["gold"] > 0) == kind]]
            for r in rng.sample(some, min(GOOD, len(some)))]
    said = lambda x, a: {None: "no usable answer", 0: "nothing is wrong"}.get(a["label"]) or f"sound {a['label']} ({x['sounds'][a['label'] - 1]}) is wrong"
    text = "\n".join(f"Word {n} ({'agent WRONG' if n <= len(wrong) else 'agent right'}): {x['word']} in \"{x['sentence']}\"; "
                     + " ".join(f"{i} {p}" for i, p in enumerate(x["sounds"], 1)) + f". Experts: {expert(x)}. Agent: {said(x, a)}; it heard: {a['reason'][:200]}"
                     for n, (x, a) in enumerate(wrong + good, 1))
    return [{"role": "user", "content": EDIT.replace("{PLAYBOOK}", G.show(book)).replace("{WORDS}", text)}]


def earlier(build):
    """The final cumulative Playbook of the project before, as the first entries of this one."""
    book = json.loads((OUT / "beans_grow.json").read_text())["learn"]["cumulative"][build][-1]["book"]
    return [{**e, "rid": f"H{i}", "kind": "earlier"} for i, e in enumerate(book, 1)]


########## run ##########

class Agent(G.Agent):
    tag = TAG

    def read(self, x):
        return P.recording(x)

    def label(self, items, book, tag, guide=False, key=MAIN):
        parse = lambda x: lambda raw: {"label": (p := P.parse(raw, x))["wrong"], "reason": p["heard"]}
        return self.each(items, tag, lambda x: P.message(x, guide, self.read(x), G.view(book, KINDS)), parse, {"label": None, "reason": ""}, key, True)

    def meets(self, items, book, tag):
        edges = [e for e in book if e["kind"] == "edge"]
        if not edges:
            return [[] for _ in items]
        looks = "\n".join(f"[{e['rid']}] {e['when']}" for e in edges)
        return self.each(items, tag, lambda x: P.message(x, False, self.read(x), looks, MEETS), lambda raw: G.parse_meets(raw, [e["rid"] for e in edges]), [], MAIN)


def run(cap_usd):
    if not P.verdict(*(lambda d: (d["items"], d["answers"][f"{MAIN}/guide"]))(json.loads((OUT / "speech_recheck.json").read_text())))["pass"] == \
            {"hears": True, "room": True, "comes back": True}:
        raise SystemExit("the recheck was not passed")
    data = prepare()
    agent = Agent(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))
    G.experiment(agent, data["rounds"], data["eval"], earlier, lesson, "speech_grow.json", base="none",
                 steps=(("none", {}), ("guide", {"guide": True})), second=SECOND)
    print(f"cost ${agent.cap.used():.4f} of ${cap_usd}")


########## report ##########

def report():
    result = json.loads((OUT / "speech_grow.json").read_text())
    met = lambda i, x, b: bool(result["meets"][b][i])
    G.table(result, {"all": lambda i, x, b: True, "wrong sound": lambda i, x, b: x["gold"] > 0, "  replaced": lambda i, x, b: x["gold"] > 0 and x["heard"] != "<DEL>",
                     "  left out": lambda i, x, b: x["heard"] == "<DEL>", "read right": lambda i, x, b: not x["gold"], "meets an edge": met})
    G.compare(result, QUESTIONS, (("guide", "none"), ("book", "guide"), ("no_edge", "none"), ("earlier", "none"), ("cumulative", "none"),
                                  ("second_book", "second_none"), *((f"round{r}", "none") for r in range(1, ROUNDS))))
    G.books(result)
