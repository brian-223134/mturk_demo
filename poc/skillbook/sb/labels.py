"""Answers, gold labels and scores at the level of one call, in the same terms as the reference scorer.

pred(call, answer)   -> the call's label piece, e.g. ["Atomic fact1"] | "Covered" | {"reason": 4}
gold(call, unit)     -> the same shape from the human labels (train only)
decisions(...)       -> scoring pairs as compare_conditions.py builds them
"""
import json
import re

from .common import GROUND_TASKS, LIST_TASKS, T

GROUND_KEY = {T["a2"]: "grounded", T["a3"]: "covered", T["a1"]: "coverage"}


def _names(call, unit):
    inp = unit["inputs"]
    return list(inp["atomic_facts"] if call.task == T["a2"] else inp["subqueries"])


def _norm(s):
    return re.sub(r"\s+", "", str(s)).lower()


def parse(call, unit, content):
    """Model reply -> (pred piece, error or None). Missing values are left out, so the scorer's defaults apply."""
    try:
        obj = json.loads(content[content.find("{"):content.rfind("}") + 1])
    except ValueError:
        return None, "not JSON"
    if call.task in LIST_TASKS:
        got = obj.get(GROUND_KEY[call.task])
        if isinstance(got, str):
            got = [got] if got.strip() and got.strip() != "[]" else []
        if not isinstance(got, list):
            return None, "no list"
        by = {_norm(n): n for n in _names(call, unit)}
        sel, bad = [], []
        for g in got:
            n = by.get(_norm(g))
            (sel.append(n) if n else bad.append(g))
        return [n for n in _names(call, unit) if n in sel], (f"unknown names {bad}" if bad else None)
    if call.task == T["a1"]:
        v = str(obj.get("coverage", "")).strip().lower()
        if v in ("covered",):
            return "Covered", None
        if v in ("not covered", "not_covered", "notcovered"):
            return "Not covered", None
        return None, f"coverage={obj.get('coverage')!r}"
    out, errs = {}, []
    for d in call.schema:
        v = obj.get(d)
        try:
            iv = int(round(float(v)))
            if 1 <= iv <= 5:
                out[d] = iv
                continue
        except (TypeError, ValueError):
            pass
        errs.append(f"{d}={v!r}")
    return out, ("; ".join(errs) or None)


def gold(call, unit):
    lab = unit["labels"]
    if call.task in GROUND_TASKS:
        return lab[call.task][call.key]
    return {d: lab[f"{call.key}_{d}"] for d in call.schema}


def decisions(call, unit, pred):
    """-> list of (gold, pred) pairs as the reference scorer counts them for this call."""
    g = gold(call, unit)
    if call.task in LIST_TASKS:
        gs, ps = set(g), set(pred or [])
        return [(n in gs, n in ps) for n in _names(call, unit)]
    if call.task == T["a1"]:
        return [(g == "Covered", str(pred or "Not covered").strip().lower() == "covered")]
    pairs = []
    for d, lab in g.items():
        if lab["mean"] is None:
            continue
        pv = (pred or {}).get(d, 3)
        pairs.append((round(lab["median"]), round(float(pv))))
    return pairs


def correct(call, unit, pred):
    return all(a == b for a, b in decisions(call, unit, pred))


def metric(task, pairs):
    if task in GROUND_TASKS:
        tp = sum(g and p for g, p in pairs)
        fp = sum((not g) and p for g, p in pairs)
        fn = sum(g and not p for g, p in pairs)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        return 2 * pr * rc / (pr + rc) if pr + rc else 0.0
    return sum(a == b for a, b in pairs) / len(pairs) if pairs else 0.0


########## text for the generator ##########

def show_label(call, piece):
    if call.task in GROUND_TASKS:
        return json.dumps({GROUND_KEY[call.task]: piece if piece is not None else ([] if call.task != T["a1"]
                                                                                  else "Not covered")}, ensure_ascii=False)
    return json.dumps({d: (piece or {}).get(d) for d in call.schema}, ensure_ascii=False)


def show_gold(call, unit):
    g = gold(call, unit)
    if call.task in GROUND_TASKS:
        return json.dumps({GROUND_KEY[call.task]: g}, ensure_ascii=False)
    return json.dumps({d: (f"{round(lab['median'])} (workers {lab['ratings']})" if lab["mean"] is not None else "n/a")
                       for d, lab in g.items()}, ensure_ascii=False)


def error_summary(task, rows):
    """rows: [(call, unit, pred)] over the whole train split."""
    if task in GROUND_TASKS:
        pairs = [p for c, u, pr in rows for p in decisions(c, u, pr)]
        tp = sum(g and p for g, p in pairs); fp = sum((not g) and p for g, p in pairs)
        fn = sum(g and not p for g, p in pairs)
        pos = {T["a2"]: "Grounded", T["a3"]: "Covered", T["a1"]: "Covered"}[task]
        wrong = sum(not correct(c, u, pr) for c, u, pr in rows)
        return (f"{pos} decisions: matched {len(pairs) - fp - fn}/{len(pairs)}, annotator said {pos} where experts did not "
                f"{fp}, annotator missed {pos} {fn}, F1 {metric(task, pairs):.3f}. Items with at least one error: "
                f"{wrong}/{len(rows)}")
    lines = []
    for d in rows[0][0].schema:
        pairs = []
        for c, u, pr in rows:
            lab = gold(c, u)[d]
            if lab["mean"] is not None:
                pairs.append((round(lab["median"]), round(float((pr or {}).get(d, 3)))))
        hi = sum(p > g for g, p in pairs); lo = sum(p < g for g, p in pairs)
        am = sum(p for _, p in pairs) / len(pairs); em = sum(g for g, _ in pairs) / len(pairs)
        lines.append(f"{d}: matched {len(pairs) - hi - lo}/{len(pairs)}, annotator too high {hi}, too low {lo}, "
                     f"annotator mean {am:.2f} vs expert median mean {em:.2f}")
    return "\n".join(lines)
