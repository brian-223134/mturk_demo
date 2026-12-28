"""Growth on playing techniques: does the agent learn from the experts' labels to name what it hears? (12-28)

The clips of CCOM-HuQin passed the check (sb/huqin.py): the main labeler works best from the sound with the published descriptions, which is where
this starts, and the Playbook has to hold what goes beyond them. Heard alone most techniques are missed; side by side several are told apart.

The expert gives the technique and its sub-type (which way a slide goes, how often the other note is hit), no reason. The generator does not hear the
clips: it sees each one drawn (spectrogram and loudness) and is told to write what can be heard.
Learning: BUILDS builds, each ROUNDS rounds of EACH clips per technique, from the four players of the check; no clip is shared between builds or was in
the check. After a round the generator reads WRONG wrong answers and one right one per technique and edits the Playbook; the round is labeled again and
an edit that lowers the number of right answers is dropped. Kinds of entries as for Beans.
Measured on three players who were never heard, on instruments of their own, TEST clips per technique. Guessing is right for 10%.

Conditions, all on the main labeler, all with the sound and the length of the clip:
  none        names of the techniques only
  guide       + published descriptions
  book        + Playbook of this project, started empty
  no_edge     the same Playbook without its edge entries
  cumulative  + Playbook that started with the final cumulative Playbook of the project before (HealthFC, Beans, speechocean762; same build)
  earlier     + that Playbook alone: rules that say nothing about playing techniques

Fixed before the run (mean of the builds; clips redrawn in groups that differ only in the number of the take; 95% interval; above 0 = yes, below 0 = it
hurts, otherwise not shown). Each question is answered on its own:
  1. book - guide, all clips                   the agent learns more from the experts' labels than the published descriptions tell it
  2. book - earlier, all clips                 it is what the rules say, not that there are rules
  3. book - no_edge, clips that meet an edge   as for Beans, asked of the labeler before any answer is seen; open below beans_grow.MIN_MET
  4. cumulative - book, all clips              carrying the earlier Playbook along helps
Beside them: the techniques that were told apart side by side in the check (HEARD) and the others, each player, the Playbook after each round, and the
second labeler with the same Playbooks. Three players are too few to say how much other players would differ.

Result (12-28; stopped once at a cap of $1.5, finished under $2.8, spent $2.20): 1. it hurts, -7.8% (-13.5% to -2.6%), 40.3% -> 32.5%; builds -10.7%
and -5.0%. 2. not shown, -4.0% (-9.2% to +0.7%); the unrelated rules alone: -3.8% (-7.9% to +0.0%) against the descriptions. 3. not shown, +0.2% (-3.9%
to +4.8%); one edge condition was said to fit nearly every clip. 4. not shown, +4.0% (-0.7% to +9.2%), and no sign of growth: all eight edits of the
cumulative Playbook were dropped, so it is the earlier one and 4 is 2 turned around. Short sounds the descriptions had right (DunG, Pizz) were mixed up
again, with the words of the rules as the reason. The second labeler went up, 14.7% -> 18.0%, but called nine clips of ten DunG.

  SB_BUDGET_USD=... ./run_debate_env.sh huqin grow [--cap 1.5]           # paid; downloads the clips first; writes runs/projects/huqin_grow.json
  ./run_debate_env.sh huqin grow-report
"""
import base64
import json
import random
from collections import Counter, defaultdict

from . import beans_grow as G, debate, huqin as H, llm, speech_grow
from .common import read_jsonl
from .projects import OUT

TAG = "projects/huqin_grow"                                # outside the tag of the check, whose cap is its own
BUILDS = G.BUILDS
ROUNDS, EACH, TEST, WRONG = 4, 5, 30, 24
MAIN, SECOND = H.MAIN, H.SECOND
UNHEARD = ("Erhu-3", "Zhuihu", "BassBanhu")
HEARD = ("DianG", "DuanG", "Trill")
KINDS = (("earlier", "From earlier projects (checking health claims, diseases in photos of bean leaves, mispronounced sounds)"), *G.KINDS[1:])
QUESTIONS = (("more than the published descriptions", "book", "guide", False), ("more than unrelated rules", "book", "earlier", False),
             ("edge cases help where they apply", "book", "no_edge", True), ("carrying the earlier Playbook helps", "cumulative", "book", False))
STROKES = {1: "separate bows", 2: "one bow"}
SUBTYPES = {"DianG": {1: "one short note added", 2: "two short notes added"}, "DunG": STROKES, "DuanG": STROKES, "TiaoG": STROKES, "PaoG": {1: "normal", 2: "inverted"},
            "Vibrato": {1: "rolling", 2: "pressing", 3: "sliding"}, "Port": {1: "up", 2: "down", 3: "up and back down", 4: "down and back up"},
            "Trill": {1: "the other note is hit once", 2: "short trill", 3: "long trill"}, "Pizz": {1: "left hand, inward", 2: "left hand, outward", 3: "right hand, inward"}}

EDIT = """# Role
You keep the Playbook of an agent that listens to short clips of a huqin (Chinese bowed string instrument) and names the playing technique. What the experts know reaches the agent only through this Playbook. The experts give the technique and its sub-type but no reason. You do not hear the clips, you see each one drawn, so work out yourself what separates the techniques.

# What the agent always gets
The sound of one clip, its length in seconds, the names of the ten techniques, and these descriptions:
{GUIDE}
# How the clips are drawn for you
Time runs from left to right over the whole clip. Upper part: spectrogram, brighter is louder, pitch rises upwards on a logarithmic scale. Lower part: loudness. The white marks at the bottom edge are 0.1 s apart.

# Two kinds of entries
- "general": what to listen for, and in which order, or what tells two techniques apart, beyond the descriptions above. At least two clips must support it.
- "edge": a sound that the descriptions and the general entries do not settle or get wrong, and the technique the experts name for it. One clip is enough. "when" says how to recognize the sound in a new clip, without naming a technique.

# Rules
- The agent only hears. Write what can be heard: number, order and length of notes, attacks, steps or slides of the pitch, how regular a change is. Never mention pictures, lines or brightness.
- Compare each wrong clip with the clips of the technique that the agent named, and look at which wrong answers come back.
- An entry must help with other players and other instruments. Do not mention clip numbers or absolute pitch.
- Do not repeat the descriptions or an entry. Revise an entry when a clip shows that it is incomplete or wrong; remove it only when it is wrong. An entry that was right for the clips you now see as right must stay right for them.
- If nothing in the drawing explains a label, write nothing.
- Entries marked "earlier" come from other projects that share this Playbook. Do not remove them because they do not apply here. Revise one only when one wording can serve all projects.

# Output
JSON only: {"edits": [{"op": "add", "kind": "general" | "edge", "when": situation or null, "do": what to listen for or decide, "why": the reason you infer or null, "clips": [numbers]} | {"op": "revise", "id": entry id, "when": ..., "do": ..., "why": ..., "clips": [numbers]} | {"op": "remove", "id": entry id}]}

# Current Playbook
{PLAYBOOK}

# Clips of this round
"""
MEETS = """# Task
A professional player performs one playing technique on a huqin (Chinese bowed string instrument). You hear the clip; it lasts {SECONDS} s. Below are descriptions of a sound, each with an id. For each one decide whether it holds for this clip. Say yes only when every part of the description fits.

{LOOKS}

# Required output (JSON)
{"meets": [ids of the descriptions that fit, or an empty list]}"""


########## clips ##########

def deal(names, instruments, each, avoid=(), seed=11):
    """-> {technique: names}, `each` clips per technique, the instruments in turn"""
    rng, out = random.Random(seed), {}
    for t in H.NAMES:
        by = defaultdict(list)
        for n in sorted(set(names) - set(avoid)):
            if n.split("/")[0] in instruments and n.split("/")[1] == t:
                by[n.split("/")[0]].append(n)
        for v in by.values():
            rng.shuffle(v)
        turn = [v[i] for i in range(each) for v in by.values() if len(v) > i][:each]
        assert len(turn) == each, f"too few clips of {t}"
        out[t] = turn
    return out


def item(name, i):
    return {"id": i, "name": name, "instrument": name.split("/")[0], "gold": name.split("/")[1], "group": name.rsplit("_", 1)[0]}


def choose(names, filmed):
    """names: every clip with sound; filmed: those with a video, which the check chose from"""
    seen = [x["name"] for part in H.choose(set(names) & set(filmed)) for x in part]
    rng, rounds = random.Random(7), {b: [] for b in BUILDS}
    learn = deal(names, H.INSTRUMENTS, len(BUILDS) * ROUNDS * EACH, seen)
    left = {t: rng.sample(v, len(v)) for t, v in learn.items()}
    for r in range(ROUNDS):
        for b in BUILDS:
            some = [left[t].pop() for t in H.NAMES for _ in range(EACH)]
            rng.shuffle(some)
            rounds[b].append([item(n, f"{b}{r}-{i:02}") for i, n in enumerate(some)])
    ev = [n for v in deal(names, UNHEARD, TEST).values() for n in v]
    rng.shuffle(ev)
    return {"rounds": rounds, "eval": [item(n, f"e{i:03}") for i, n in enumerate(ev)]}


########## Playbook ##########

def expert(x):
    kind = SUBTYPES.get(x["gold"], {}).get(int(x["name"].split("/")[-1].split("_")[3]))
    return x["gold"] + (f" ({kind})" if kind else "")


def lesson(book, items, answers, seed):
    """What the generator reads: wrong answers, and one right one of each technique. None when nothing is wrong."""
    rng, rows = random.Random(seed), list(zip(items, answers))
    wrong = [r for r in rows if r[1]["label"] != r[0]["gold"]]
    if not wrong:
        return None
    wrong = rng.sample(wrong, min(WRONG, len(wrong)))
    good = [rng.choice(some) for t in H.NAMES if (some := [r for r in rows if r[1]["label"] == r[0]["gold"] == t])]
    content = [{"type": "text", "text": EDIT.replace("{GUIDE}", H.GUIDE).replace("{PLAYBOOK}", G.show(book))}]
    for n, (x, a) in enumerate(wrong + good, 1):
        wave, rate = H.samples(H.path(x, ".wav").read_bytes())
        content += [{"type": "text", "text": f"Clip {n} ({'WRONG' if n <= len(wrong) else 'right'}), {len(wave) / rate:.2f} s. Expert: {expert(x)}. Agent: {a['label']}. "
                                             f"Agent's reason: {a['reason'][:300]}"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(H.drawing(wave, rate, 600, 340)).decode()}}]
    return [{"role": "user", "content": content}]


def earlier(build):
    """The final cumulative Playbook of the project before, as the first entries of this one."""
    book = json.loads((OUT / "speech_grow.json").read_text())["learn"]["cumulative"][build][-1]["book"]
    return [{**e, "rid": f"H{i}", "kind": "earlier"} for i, e in enumerate(book, 1)]


########## run ##########

class Agent(G.Agent):
    tag = TAG

    def label(self, items, book, tag, guide=True, key=MAIN):
        return self.each(items, tag, lambda x: H.message(x, "sound", "guide" if guide else "none", G.view(book, KINDS)), H.parse, {"label": None, "reason": ""}, key)

    def meets(self, items, book, tag):
        edges = [e for e in book if e["kind"] == "edge"]
        if not edges:
            return [[] for _ in items]
        text = MEETS.replace("{LOOKS}", "\n".join(f"[{e['rid']}] {e['when']}" for e in edges))

        def message(x):
            wave, rate = H.samples(H.path(x, ".wav").read_bytes())
            return [{"role": "user", "content": [H.heard(wave, rate), {"type": "text", "text": text.replace("{SECONDS}", f"{len(wave) / rate:.2f}")}]}]
        return self.each(items, tag, message, lambda raw: G.parse_meets(raw, [e["rid"] for e in edges]), [], MAIN)


def prepare():
    data = choose(*map(set, (H.contents()["wav"], H.contents()["mp4"])))
    H.prepare([x for b in BUILDS for r in data["rounds"][b] for x in r] + data["eval"], False)
    return data


def run(cap_usd):
    data = prepare()
    agent = Agent(debate.Cap(cap_usd, before=sum(r.get("cost") or 0 for r in read_jsonl(llm.USAGE_LOG) if r["tag"].startswith(TAG + "/"))))
    G.experiment(agent, data["rounds"], data["eval"], earlier, lesson, "huqin_grow.json", base="guide", steps=(("guide", {}), ("none", {"guide": False})), second=SECOND)
    print(f"cost ${agent.cap.used():.4f} of ${cap_usd}")


########## report ##########

def report():
    result = json.loads((OUT / "huqin_grow.json").read_text())
    G.table(result, {"all": lambda i, x, b: True, "told apart in check": lambda i, x, b: x["gold"] in HEARD, "others": lambda i, x, b: x["gold"] not in HEARD,
                     **{t: lambda i, x, b, t=t: x["gold"] == t for t in H.NAMES}, **{p: lambda i, x, b, p=p: x["instrument"] == p for p in UNHEARD},
                     "meets an edge": lambda i, x, b: bool(result["meets"][b][i])})
    G.compare(result, QUESTIONS, (("guide", "none"), ("book", "none"), ("no_edge", "guide"), ("earlier", "guide"), ("cumulative", "guide"), ("second_book", "second_guide"),
                                  *((f"round{r}", "guide") for r in range(1, ROUNDS))))
    for name, pick in (("told apart in the check", True), ("the others", False)):
        if d := G.diff(result, "book", "guide", lambda i, x, b: (x["gold"] in HEARD) == pick):
            print(f"  book - guide, techniques {name}: {d[0]:+.1%} ({d[1]:+.1%} to {d[2]:+.1%})")
    for n in dict.fromkeys(k.split("/")[0] for k in result["answers"]):
        said = Counter(a["label"] for b in BUILDS for a in G.answers(result, n, b))
        print(f"  says, {n} (both builds): " + ", ".join(f"{k} {v}" for k, v in said.most_common()))
    G.books(result)


if __name__ == "__main__":
    prepare()
