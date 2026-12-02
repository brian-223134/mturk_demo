"""Markdown Skillbook for the external datasets, built with the reference procedure (handoff README §2) on train only.

  0  train labeled without a Skillbook (runs/ext/L_<primary>, primary labeler) -> first best score (accuracy against gold_main)
  1  edit prompt (method/skillbook_edit_prompt.md, verbatim): up to 40 mislabeled units + correctly labeled units from
     the same calls -> add / revise / remove edits (each needs >= 2 cited items), applied by code
  2  relabel train with the candidate -> accepted if the score beats the best so far
  3  if not: repair prompt (method/repair_prompt.md) with fixed and broken units -> relabel -> accepted, or the
     round's edits become "rejected edits" for the next round
  two rounds; if nothing was accepted, the candidate with the best train score is used.
Same as sb/build.py without the graph and the concept tagging (the Skillbook is markdown, decision 11-16).

  ./run_ext_env.sh ... is for sb.ext; this one: OPENROUTER_KEY=... SB_BUDGET_USD=70 .venv/bin/python -m sb.ext_book
"""
import json
import math
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import ext, llm
from .common import DATA, GENERATOR, PRIMARY, read_jsonl
from .render import GUIDE_HEAD

MAX_MIS, MAX_COR = 40, 40
ITEM_BUDGET = 320_000          # characters of item text per generator prompt (as in sb/build.py)
ITEM_CUT = 6000                # one item's text in the generator prompt


def _template(name):
    return (DATA / "method" / name).read_text(encoding="utf-8").strip("\n")


def fill(template, **parts):
    out = template
    for k, v in parts.items():
        out = out.replace("{" + k + "}", v)
    return out


def ask(prompt, tag, key):
    for attempt in range(2):
        settings = {**GENERATOR, **({"user": f"retry{attempt}"} if attempt else {})}
        content, _ = llm.chat([{"role": "user", "content": prompt}], settings, tag)
        try:
            obj = llm.parse_json(content)
            if key in obj:
                return obj
        except ValueError:
            pass
    raise llm.LLMError(f"{tag}: no '{key}' in the reply")


def show_skillbook(rules):
    return "\n".join(f"[{r['rid']}] {r['text']}" for r in rules) or "(empty)"


def apply_edits(rules, edits):
    out = [dict(r) for r in rules]
    by = {r["rid"]: r for r in out}
    nxt = max([int(r["rid"][1:]) for r in out] + [0]) + 1
    applied, notes = [], []
    for e in edits or []:
        op, items = e.get("op"), e.get("items") or []
        if op in ("add", "revise") and (len(items) < 2 or not str(e.get("text") or "").strip()):
            notes.append(f"skipped {op} {e.get('id', '')}: fewer than 2 items"); continue
        if op == "add":
            r = {"rid": f"R{nxt}", "text": e["text"].strip(), "items": items}
            nxt += 1; out.append(r); by[r["rid"]] = r
        elif op == "revise" and e.get("id") in by:
            by[e["id"]].update(text=e["text"].strip(), items=items)
        elif op == "remove" and e.get("id") in by:
            out.remove(by.pop(e["id"]))
        else:
            notes.append(f"skipped {op} {e.get('id', '')}: unknown rule id"); continue
        applied.append(e)
    return out, applied, notes


def fit(lists, budget=ITEM_BUDGET):
    total = sum(len(t) for lst in lists for _, t in lst)
    if total <= budget:
        return lists
    lo, hi = 0.0, 1.0
    for _ in range(30):
        mid = (lo + hi) / 2
        size = sum(len(t) for lst in lists for _, t in lst[:max(1, math.ceil(mid * len(lst)))] if lst)
        lo, hi = (mid, hi) if size <= budget else (lo, mid)
    return [lst[:max(1, math.ceil(lo * len(lst)))] if lst else lst for lst in lists]


def numbered(items, prefix=""):
    return "\n\n".join(f"[{prefix}{n}]\n{t}" for n, (_, t) in enumerate(items, 1)) or "(none)"


########## dataset side ##########

class Book:
    def __init__(self, ds):
        self.ds = ds
        self.calls = ext.calls(ds, "train")
        self.units = [(ci, ui) for ci, c in enumerate(self.calls) for ui in range(len(c["units"]))]
        self.gold = [ext.gold_main(ds, self.calls[ci]["units"][ui]) for ci, ui in self.units]
        self.log = []

    def preds_from(self, raws):
        p = [ext.parse1(self.ds, c, raws.get(c["id"], "")) for c in self.calls]
        return [p[ci][ui] for ci, ui in self.units]

    def score(self, preds):
        pairs = [(p, g) for p, g in zip(preds, self.gold) if g is not None]
        return sum(p == g for p, g in pairs) / len(pairs)

    def relabel(self, rules, rnd):
        tag = f"ext/book/{self.ds}/{rnd}"

        def one(c):
            try:
                with ext.multi.confx.POOL:
                    content, _ = llm.chat([{"role": "user", "content": ext.prompt1(self.ds, c, [r["text"] for r in rules])}],
                                          ext.SETTINGS[PRIMARY], tag)
                return c["id"], content
            except llm.BudgetExceeded:
                raise
            except llm.LLMError:
                return c["id"], ""
        with ThreadPoolExecutor(24) as ex:
            raws = dict(ex.map(one, self.calls))
        preds = self.preds_from(raws)
        return preds, self.score(preds)

    def ok(self, k, preds):
        return self.gold[k] is not None and preds[k] == self.gold[k]

    def text(self, k, lines):
        ci, ui = self.units[k]
        c, u = self.calls[ci], self.calls[ci]["units"][ui]
        item = c["item"] if len(c["item"]) <= ITEM_CUT else c["item"][:ITEM_CUT] + " ..."
        unit = u["key"] + (f" ({u['text']})" if "text" in u else "")
        return f"{item.rstrip()}\n\nunit: {unit}\n" + "\n".join(lines) + f"\nindividual expert labels: {u['ratings']}"

    def labelled(self, k, pred):
        return self.text(k, [f"annotator label: {pred}", f"expert label: {self.gold[k]}"])

    def edit_items(self, preds, seed):
        wrong = [k for k in range(len(self.units)) if self.gold[k] is not None and not self.ok(k, preds)]
        pick = sorted(random.Random(seed).sample(wrong, min(MAX_MIS, len(wrong))))
        calls_ = []
        for k in pick:
            if self.units[k][0] not in calls_:
                calls_.append(self.units[k][0])
        pools = {ci: [k for k in range(len(self.units)) if self.units[k][0] == ci and self.ok(k, preds)] for ci in calls_}
        cor = []
        while len(cor) < MAX_COR and any(pools.values()):
            for ci in calls_:
                if pools[ci] and len(cor) < MAX_COR:
                    cor.append(pools[ci].pop(0))
        mis = [(k, self.labelled(k, preds[k])) for k in pick]
        cor = [(k, self.labelled(k, preds[k])) for k in sorted(cor)]
        return fit([mis, cor])

    def error_summary(self, preds):
        pairs = [(p, g) for p, g in zip(preds, self.gold) if g is not None]
        n, ok = len(pairs), sum(p == g for p, g in pairs)
        lines = [f"Agreement with the experts: {ok} of {n} labels ({ok / n:.1%})."]
        if self.ds in ext.CLASSES:
            cnt = Counter((p, g) for p, g in pairs if p != g)
            lines += [f"Annotator {p} where the experts said {g}: {m}" for (p, g), m in cnt.most_common()]
        else:
            hi = sum(p is not None and p > g for p, g in pairs); lo = sum(p is not None and p < g for p, g in pairs)
            lines.append(f"Annotator higher than the experts: {hi} ({hi / n:.1%}); lower: {lo} ({lo / n:.1%}).")
            for d in ext.DIMS[self.ds]:
                sub = [(p, g) for (p, g), (ci, ui) in zip(zip(preds, self.gold), self.units)
                       if g is not None and self.calls[ci]["units"][ui]["key"] == d]
                h = sum(p is not None and p > g for p, g in sub); l_ = sum(p is not None and p < g for p, g in sub)
                lines.append(f"- {d}: agreement {sum(p == g for p, g in sub) / len(sub):.1%}, higher {h}, lower {l_}")
        return "\n".join(lines)

    def run(self):
        ds, instr = self.ds, ext.INSTR[self.ds]
        raws0 = {r["id"]: r["raw"] for r in read_jsonl(ext.OUT / f"L_{PRIMARY}" / f"{ds}_train.jsonl")}
        preds0 = self.preds_from(raws0)
        score0 = self.score(preds0)
        best = {"rules": [], "preds": preds0, "score": score0, "round": "0"}
        self.log.append({"round": "0", "score": score0, "accepted": True, "n_rules": 0})
        print(f"[{ds}] round 0 (w/o.) train {score0:.3f}", flush=True)
        candidates, rejected = [], []
        pdir = ext.OUT / "skillbook" / "prompts"
        pdir.mkdir(parents=True, exist_ok=True)
        for rnd in (1, 2):
            mis, cor = self.edit_items(best["preds"], seed=rnd)
            prompt = fill(_template("skillbook_edit_prompt.md"), TASK_INSTRUCTIONS=instr,
                          CURRENT_SKILLBOOK=show_skillbook(best["rules"]), ERROR_SUMMARY=self.error_summary(best["preds"]),
                          MISLABELED_ITEMS=numbered(mis), CORRECT_ITEMS=numbered(cor, "C"),
                          REJECTED_EDITS=json.dumps(rejected, ensure_ascii=False, indent=1) if rejected else "(none)")
            (pdir / f"{ds}_r{rnd}.md").write_text(prompt)
            edits = ask(prompt, f"ext/gen/{ds}/r{rnd}", "edits")["edits"]
            rules, applied, notes = apply_edits(best["rules"], edits)
            preds, score = self.relabel(rules, f"r{rnd}")
            cand = {"rules": rules, "preds": preds, "score": score, "round": str(rnd), "applied": applied}
            candidates.append(cand)
            ok = score > best["score"]
            self.log.append({"round": str(rnd), "score": score, "accepted": ok, "n_rules": len(rules), "notes": notes})
            print(f"[{ds}] round {rnd}: {len(rules)} rules, train {score:.3f} "
                  f"({'accepted' if ok else 'rejected'}; best {best['score']:.3f})", flush=True)
            if ok:
                best = cand
                continue
            n = len(self.units)
            fixed = [(k, self.labelled(k, preds[k])) for k in range(n) if not self.ok(k, best["preds"]) and self.ok(k, preds)]
            broken = [(k, self.text(k, [f"label before: {best['preds'][k]}", f"label after: {preds[k]}",
                                        f"expert label: {self.gold[k]}"]))
                      for k in range(n) if self.ok(k, best["preds"]) and not self.ok(k, preds)]
            rng = random.Random(100 + rnd)
            fixed = sorted(rng.sample(fixed, min(MAX_MIS, len(fixed))))
            broken = sorted(rng.sample(broken, min(MAX_MIS, len(broken))))
            fixed, broken = fit([fixed, broken])
            prompt = fill(_template("repair_prompt.md"), TASK_INSTRUCTIONS=instr, SKILLBOOK=show_skillbook(rules),
                          FIXED_ITEMS=numbered(fixed, "F"), BROKEN_ITEMS=numbered(broken, "B"))
            (pdir / f"{ds}_r{rnd}fix.md").write_text(prompt)
            rep = ask(prompt, f"ext/gen/{ds}/r{rnd}fix", "edits")
            rules2, applied2, notes2 = apply_edits(rules, rep["edits"])
            preds2, score2 = self.relabel(rules2, f"r{rnd}fix")
            fix = {"rules": rules2, "preds": preds2, "score": score2, "round": f"{rnd}fix", "applied": applied2}
            candidates.append(fix)
            ok = score2 > best["score"]
            self.log.append({"round": f"{rnd}fix", "score": score2, "accepted": ok, "n_rules": len(rules2),
                             "diagnosis": rep.get("diagnosis"), "notes": notes2})
            print(f"[{ds}] round {rnd} repair: {len(rules2)} rules, train {score2:.3f} "
                  f"({'accepted' if ok else 'rejected'})", flush=True)
            if ok:
                best = fix
            else:
                rejected += applied
        final = best if best["round"] != "0" else max(candidates, key=lambda c: c["score"])
        md = GUIDE_HEAD + ("\n\n" + "\n".join(f"- {r['text']}" for r in final["rules"]) if final["rules"] else "") + "\n"
        (ext.OUT / "skillbook" / f"{ds}.md").write_text(md, encoding="utf-8")
        summary = {"dataset": ds, "final_round": final["round"], "final_score": final["score"], "noskill_score": score0,
                   "rounds": self.log, "rules": [{"rid": r["rid"], "text": r["text"], "items": r.get("items")}
                                                 for r in final["rules"]]}
        (ext.OUT / "skillbook" / f"{ds}.build.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
        print(f"[{ds}] final {final['round']}: {len(final['rules'])} rules, train {final['score']:.3f} (w/o. {score0:.3f})",
              flush=True)
        return summary


def main(datasets):
    with ThreadPoolExecutor(len(datasets)) as ex:
        futs = {ds: ex.submit(Book(ds).run) for ds in datasets}
        for ds, f in futs.items():
            try:
                f.result()
            except Exception as e:
                print(f"[{ds}] FAILED: {type(e).__name__}: {e}", flush=True)
    print(f"spent so far (whole runs/): ${llm.total_spent():.2f}")


if __name__ == "__main__":
    main(sys.argv[1:] or ext.DATASETS)
