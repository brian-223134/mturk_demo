"""HealthFC (750 health claims with evidence sentences and an expert verdict): parts of the stream and labeling prompts.

  seed (50)  -> first Playbook
  r1..r5 (80 each) -> rounds: label, route, learn
  holdout (300) -> only measured, never learned from

Claims from the same article stay in one part: they share evidence, so splitting them would leak answers.
The experts' explanation is material for the Playbook. It states the verdict, so it is never shown to a labeler.
"""
import csv
import hashlib
import json
import re

from .common import ROOT
from .multi10 import RUBRIC10, _g, _loose
from .render import GUIDE_HEAD

RAW = ROOT / "ext_data" / "raw" / "healthfc" / "Datensatz.csv"
LABELS = ("Supported", "Not enough information", "Refuted")          # column "label" is the index
PARTS = {"seed": 50, **{f"r{i}": 80 for i in range(1, 6)}, "holdout": 300}
BASES = ("direct result", "no studies", "weak or conflicting studies", "indirect evidence", "authors' conclusion")

INSTR = """You are given a health claim (often phrased as a question) and evidence sentences taken from a medical fact-checking article. Decide what the evidence says about the claim:
- Supported: the evidence indicates that the claim is true or probably true.
- Refuted: the evidence indicates that the claim is false or probably false.
- Not enough information: the evidence does not allow a verdict, because studies are missing, too weak or contradictory.
Use only the evidence sentences, not your own medical knowledge."""


########## data ##########

def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def load(path=RAW):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{"id": f"hfc{i}", "group": x["url"].strip(), "claim": x["en_claim"].strip(),
                 "evidence": sentences(x["en_top_sentences"]), "explanation": x["en_explanation"].strip(),
                 "gold": LABELS[int(x["label"])]} for i, x in enumerate(csv.DictReader(f))]


def split(items, parts=PARTS):
    """-> {part: items}. Whole articles, in hash order, each to the part that is emptiest relative to its size.
    Articles with several claims go first, so that single claims can fill every part exactly."""
    groups = {}
    for x in items:
        groups.setdefault(x["group"], []).append(x)
    order = sorted(groups.values(), key=lambda g: (len(g) == 1, hashlib.sha256(g[0]["group"].encode()).hexdigest()))
    out = {p: [] for p in parts}
    for g in order:
        free = {p: n - len(out[p]) for p, n in parts.items() if n - len(out[p]) >= len(g)}
        if not free:
            raise ValueError("the parts are too small for the data")
        out[max(free, key=lambda p: free[p] / parts[p])].extend(g)
    return out


########## prompts ##########

def item_text(x):
    return (f"## Claim\n{x['claim']}\n\n## Evidence sentences\n"
            + "\n".join(f"- [E{i}] {s}" for i, s in enumerate(x["evidence"], 1)))


def context(x, rules=()):
    """Instructions, Playbook (only when it has rules) and item: the part every role sees."""
    parts = ["# Task instructions\n" + INSTR]
    if rules:
        parts.append("# Annotation guide\n" + GUIDE_HEAD + "\n\n" + "\n".join(f"- [{r['rid']}] {r['text']}" for r in rules))
    return "\n\n".join(parts + ["# Item\n" + item_text(x)])


def _output(schema):
    return "# Required output (JSON)\n" + json.dumps(schema, ensure_ascii=False)


EVIDENCE = 'list of the evidence sentence names that decide it, e.g. ["E2"]'
LABEL_SCHEMA = {"evidence": EVIDENCE, "basis": "one of: " + " | ".join(BASES),
                "rule": 'name of the guide rule that decides it, or "none"', "reason": "one sentence",
                "label": "one of: " + " | ".join(LABELS)}
ARGUE_SCHEMA = {"label": "the label you argue for", "evidence": EVIDENCE,
                "rule": 'name of the guide rule you rely on, or "none"', "argument": "at most 3 sentences"}


def label_prompt(x, rules=()):
    return context(x, rules) + "\n\n" + _output(LABEL_SCHEMA)


def support_prompt(x, label, rules=()):
    return (context(x, rules) + f"\n\n# Your role\nAn annotator chose \"{label}\". You are the supporting side of a debate: "
            f"make the strongest honest case that \"{label}\" is correct. Rely on the evidence sentences and the guide only. "
            "Do not invent facts.\n\n" + _output(ARGUE_SCHEMA))


def oppose_prompt(x, label, rules=()):
    others = " or ".join(f'"{v}"' for v in LABELS if v != label)
    return (context(x, rules) + f"\n\n# Your role\nAn annotator chose \"{label}\". You are the opposing side of a debate: "
            f"pick the more plausible of {others} and make the strongest honest case that it is correct and that \"{label}\" "
            "is wrong. Rely on the evidence sentences and the guide only. Do not invent facts.\n\n" + _output(ARGUE_SCHEMA))


def supporter_first(x):
    """Order in which the judge reads the two sides: fixed per item, about half and half."""
    return int(hashlib.sha256(("order|" + x["id"]).encode()).hexdigest(), 16) % 2 == 0


def judge_prompt(x, support, oppose, rules=()):
    """The judge is not told which side defends the first label."""
    sides = [support, oppose] if supporter_first(x) else [oppose, support]
    text = "\n\n".join(f"## Side {n}: \"{s['label']}\"\nEvidence: {', '.join(s['evidence']) or '-'}\n{s['argument']}"
                       for n, s in zip("AB", sides))
    return (context(x, rules) + "\n\n# Debate\nTwo sides argued about this item. Each side was told which position to take, so a "
            "confident tone is not evidence. Check every argument against the evidence sentences, then decide the label "
            f"yourself. It may be any of the three labels.\n\n{text}\n\n" + _output(LABEL_SCHEMA))


def grade_prompt():
    return ("# Confidence\n" + RUBRIC10 + "\n\nKnown weak spots for this task: none recorded yet.\n\n"
            + _output({"confidence": "integer 1-10: your confidence in the label you gave above"}))


########## replies ##########

def _obj(raw):
    try:
        obj = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def norm_label(v):
    v = str(v or "").strip().strip('"').lower()
    return next((k for k in LABELS if k.lower() == v), None)


def _evidence(v, x):
    """Named sentences that exist in the item, in order."""
    found = {int(n) for n in re.findall(r"E(\d+)", " ".join(map(str, v)) if isinstance(v, list) else str(v or ""))}
    return [f"E{n}" for n in sorted(found) if 1 <= n <= len(x["evidence"])]


def parse_label(raw, x):
    o = _obj(raw)
    basis = str(o.get("basis") or "").strip().lower()
    return {"label": norm_label(o.get("label")), "evidence": _evidence(o.get("evidence"), x),
            "basis": basis if basis in BASES else None, "rule": str(o.get("rule") or "none").strip().strip("[]"),
            "reason": str(o.get("reason") or "").strip()}


def parse_side(raw, x):
    o = _obj(raw)
    return {"label": norm_label(o.get("label")), "evidence": _evidence(o.get("evidence"), x),
            "argument": str(o.get("argument") or "").strip()}


def parse_grade(raw):
    g = _g(_obj(raw).get("confidence"))
    return g if g is not None else _g(_loose(raw, "confidence"))
