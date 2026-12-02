"""Labeling prompts in the reference format, one call per chunk / subquery / item.

  # Task instructions      (the template's instruction panel, as the reference used it)
  # Annotation guide       (skillbook; left out for w/o.)
  # Item                   (one chunk, one subquery or one item r_i)
  # Required output (JSON)

The wording follows the reference example prompts exactly (checked by `python -m sb check-render`).
Criteria and section names come from the templates' JS constants.
"""
import html as htmllib
import json
import re
from dataclasses import dataclass
from functools import lru_cache

from .common import DATA, DS_B, GROUND_TASKS, REF, T
from .jslit import js_const

LIKERT_LINE = "Rating (choose one): 1 = Very Poor / 2 = Poor / 3 = Average / 4 = Good / 5 = Excellent"
GUIDE_HEAD = ("This guide describes how experienced human annotators actually apply the instructions. "
              "Follow it in addition to the instructions.")
TEMPLATE = {T[k]: v for k, v in DS_B["templates"].items()}   # task -> worker template file


@dataclass
class Call:
    task: str
    unit_id: str
    key: str            # "Chunk 3" | "Core subquery1" | "r_4"
    item: str           # text under "# Item"
    schema: dict        # the "# Required output (JSON)" object

    @property
    def call_id(self):
        return f"{self.unit_id}#{self.key}"


@lru_cache(maxsize=None)
def instructions(task):
    return json.loads((REF / "reference_instructions_in_prompt.json").read_text())[task]["text"]


@lru_cache(maxsize=None)
def _script(name):
    src = (DATA / "templates" / DS_B["dir"] / f"{name}.html").read_text(encoding="utf-8")
    return "\n".join(re.findall(r"(?s)<script[^>]*>(.*?)</script>", src))


def const(task, name):
    return js_const(_script(TEMPLATE[task]), name)


def criteria_text(fragment):
    """'<strong>X:</strong><ul><li>a</li><li>b</li></ul>' -> 'X:- a\\n- b' (the reference flattening)."""
    s = re.sub(r"(?i)<li\b[^>]*>", "\n- ", fragment)
    s = re.sub(r"<[^>]+>", "", s)
    s = htmllib.unescape(s)
    lines = [ln.strip() for ln in s.split("\n")]
    first, rest = lines[0], [ln for ln in lines[1:] if ln]
    return first + "\n".join(rest) if rest else first


def br(text):
    return re.sub(r"(?i)<br\s*/?>", "\n", "" if text is None else str(text))


def prompt(call, guide_rules=None):
    """Full user prompt. guide_rules=None -> w/o. Skillbook (the guide section is left out)."""
    parts = ["# Task instructions\n" + instructions(call.task)]
    if guide_rules is not None:
        body = GUIDE_HEAD + ("\n\n" + "\n".join(f"- {r}" for r in guide_rules) if guide_rules else "")
        parts.append("# Annotation guide\n" + body)
    parts.append("# Item\n" + call.item)
    parts.append("# Required output (JSON)\n" + json.dumps(call.schema, ensure_ascii=False))
    return "\n\n".join(parts)


########## dataset A ##########

def _ground_calls(task, unit):
    inp = unit["inputs"]
    facts, subqs, chunks = inp["atomic_facts"], inp["subqueries"], inp["chunks"]
    out = []
    if task == T["a2"]:
        for ch, text in chunks.items():
            lines = [f"## {ch}", text, "", "## Atomic Facts"] + [f"- [{n}] {t}" for n, t in facts.items()]
            lines += ["", "For each Atomic Fact: Is this atomic fact grounded by the chunk?  (Grounded / Not Grounded)"]
            out.append(Call(task, unit["id"], ch, "\n".join(lines),
                            {"grounded": 'list of Atomic Fact names (e.g. "Atomic fact2") that are Grounded; [] if none'}))
    elif task == T["a3"]:
        for ch, text in chunks.items():
            lines = [f"## {ch}", text, "", "## Subqueries"] + [f"- [{n}] {t}" for n, t in subqs.items()]
            lines += ["", "For each Subquery: Is this Subquery can be covered by the chunk?  (Covered / Not Covered)"]
            out.append(Call(task, unit["id"], ch, "\n".join(lines),
                            {"covered": 'list of Subquery names (e.g. "Core subquery1") that are Covered; [] if none'}))
    else:
        pre = inp["query_fact_relevance_preselected"]
        for sq, text in subqs.items():
            sel = [f for f in pre.get(sq, []) if f in facts]
            lines = ["## Subquery", f"[{sq}] {text}", "", "## Atomic Facts (pre-selected for this subquery)"]
            lines += [f"- [{f}] {facts[f]}" for f in sel] or ["(No relevant atomic facts found for this subquery.)"]
            lines += ["", "Do the provided Atomic Facts fully cover the Subquery?  (Covered / Not Covered)"]
            out.append(Call(task, unit["id"], sq, "\n".join(lines), {"coverage": '"Covered" or "Not covered"'}))
    return out


########## dataset B ##########

def _price(task, inp, i):
    price = inp["product_price"][i]
    disc = inp.get("discount_price", [None] * (i + 1))[i]
    if task == T["b4"]:
        if disc and str(disc).strip() and disc != price:
            rate = inp.get("discount_rate", [None] * (i + 1))[i]
            pct = (f"{float(rate) * 100:g}" if float(rate) < 1 else f"{float(rate):g}") if rate else ""
            return f"Original: ${price} -> Discount: ${disc}" + (f" ({pct}% OFF)" if pct else "")
        return f"${price}"
    if disc and disc != price:
        return f"Original: ${price} -> Discount: ${disc}"
    return f"${price}"


def _rate(question):
    return [question, LIKERT_LINE, ""]


def _format_type(t):
    return re.sub(r"\b\w", lambda m: m.group(0).upper(), str(t or "").replace("_", "-"))


def _rating_calls(task, unit):
    inp, dims, out = unit["inputs"], unit["dims"], []
    for i in range(unit["n_items"]):
        if task == T["b3"]:
            dt = str(inp["decision_type"][i] or "").lower().replace("-", "_")
            cfg = const(task, "CRITERIA")["non_purchase" if "non" in dt else "purchase"]
            lines = ["## Product Information", f"Product Name: {inp['product_title'][i]}",
                     f"Category: {inp['product_category'][i]}", f"Price: ${inp['unit_price'][i]}", "",
                     f"## {cfg['label']}", "Evaluation Criteria", criteria_text(cfg["criteria"]), "",
                     "Reason:", br(inp["reason"][i]), ""] + _rate("How well does this reason meet the criteria above?")
        elif task == T["b1"]:
            labels, crit = const(task, "SEC_LABELS"), const(task, "SEC_CRITERIA")
            lines = ["## Product Information", f"Product Name: {inp['product_name'][i]}",
                     f"Category: {inp['product_category'][i]}", f"Price: {_price(task, inp, i)}", ""]
            for s, key in enumerate(const(task, "SEC_KEYS")):
                lines += [f"## {s + 1}. {labels[s]}", "Evaluation Criteria", criteria_text(crit[s]), "",
                          "Script:", br(inp[key][i]), ""] + _rate("How well does this section meet the criteria above?")
        elif task == T["b2"]:
            lines = ["## Product Information", f"Product: {inp['product_title'][i]}",
                     f"Product ID: {inp['product_id'][i]}", f"Inquiry Type: {_format_type(inp['type'][i])}", ""]
            script = inp["broadcast_script"][i]
            if script and str(script).strip():
                lines += ["## Original Broadcast Script (Reference)", br(script), ""]
            lines += ["## Customer Service Conversation", "Evaluation Criteria",
                      criteria_text(const(task, "CONV_CRITERIA")), "", "Conversation:", br(inp["conversation_history"][i]),
                      ""] + _rate("How natural and realistic does this conversation feel as an actual CS inquiry?")
        else:  # b4
            labels, crit = const(task, "REV_LABELS"), const(task, "REV_CRITERIA")
            ctx_labels = const(task, "REV_CONTEXT_LABELS")
            ctx = [inp["broadcast_context"][i], inp["pre_inquiry_context"][i], inp["post_inquiry_context"][i],
                   inp["product_features"][i]]
            lines = ["## Product Information", f"Product Name: {inp['product_title'][i]}",
                     f"Category: {inp['product_category'][i]}", f"Price: {_price(task, inp, i)}", ""]
            for r, key in enumerate(const(task, "REV_KEYS")):
                lines += [f"## {r + 1}. {labels[r]}", "Evaluation Criteria", criteria_text(crit[r]), ""]
                if ctx[r] and str(ctx[r]).strip():
                    lines += [f"{ctx_labels[r]}:", br(ctx[r]), ""]
                lines += [f"Buyer's Rating: {inp[key + '_rating'][i]} / 5", "Review:", br(inp[key + "_review"][i]), ""]
                lines += _rate("How well does this review meet the criteria above?")
        schema = {d: "integer 1-5" for d in dims}
        out.append(Call(task, unit["id"], f"r_{i}", "\n".join(lines), schema))
    return out


def calls(task, unit):
    if task in tuple(GROUND_TASKS):
        return _ground_calls(task, unit)
    return _rating_calls(task, unit)
