"""Preparation for the project experiment: edits judged one by one, and what each part may read (no API calls)."""
import json

from sb import debate, ext, hfc, projects as P

ITEMS = [{"id": f"i{i}", "group": f"g{i}", "gold": "A", "body": f"b{i}"} for i in range(10)]
OLD = ["A"] * 5 + ["B"] * 5                               # items 5-9 are wrong
ADD = lambda t: {"op": "add", "text": t, "items": ["1", "2"]}


def _labels(effect):
    """effect: rule text -> (items it fixes, items it breaks)."""
    def label_all(rules, name):
        out = list(OLD)
        for r in rules:
            fixes, breaks = effect.get(r["text"], ((), ()))
            for i in fixes:
                out[i] = "A"
            for i in breaks:
                out[i] = "B"
        return out
    return label_all


def test_a_good_edit_survives_a_bad_one_in_the_same_update():
    f = _labels({"good": ((5, 6), ()), "bad": ((7,), (0, 1, 2, 3)), "even": ((8,), (4,)), "fine": ((9,), ())})
    rules, preds, log = P.judge_each([], [ADD("good"), ADD("bad"), ADD("even"), ADD("fine")], ITEMS, OLD, f)
    assert [r["text"] for r in rules] == ["good", "fine"] and log["kept"] == 2 and sum(p == "A" for p in preds) == 8
    assert [e["stays"] for e in log["edits"]] == [True, False, False, True]


def test_edits_that_clash_leave_only_the_best_one():
    def f(rules, name):
        t = {r["text"] for r in rules}
        return OLD if t == {"x", "y"} else _labels({"x": ((5, 6), ()), "y": ((7,), ())})(rules, name)
    rules, preds, log = P.judge_each([], [ADD("y"), ADD("x")], ITEMS, OLD, f)
    assert [r["text"] for r in rules] == ["x"] and log["kept"] == 1 and preds[5:7] == ["A", "A"]


def test_nothing_changes_when_no_edit_helps():
    base = [{"rid": "R1", "text": "old"}]
    rules, preds, log = P.judge_each(base, [ADD("bad"), {"op": "revise", "id": "R9", "text": "t", "items": [1, 2]}], ITEMS, OLD,
                                     _labels({"bad": ((), (1,))}))
    assert rules == base and preds == OLD and log["kept"] == 0 and len(log["edits"]) == 1


def test_learning_stops_between_rounds_and_passes_on_rejected_edits():
    class Plain(P.Project):
        name, instr = "plain", "INSTRUCTIONS"
    prompts = []

    def generate(prompt, name):
        prompts.append(prompt)
        return {"edits": [ADD("good"), ADD("bad")] if name == "round1" else []}
    f = _labels({"good": ((5,), ()), "bad": ((), (0,))})
    book = P.learn(Plain(), ITEMS, f, generate, go_on=lambda n: False)
    assert len(prompts) == 1 and book["rounds"][-1]["skipped"] and book["learn_with"] == .6 and book["learn_without"] == .5
    prompts.clear()
    P.learn(Plain(), ITEMS, f, generate)
    assert len(prompts) == 2 and '"text": "bad"' in prompts[1] and "[R1] good" in prompts[1]


def _csv(path):
    cols = ["transcript_id", "video_url", "annotator_id", "utterance_id", "interlocutor", "utterance_text", "main_therapist_behaviour",
            "mi_quality", "question_subtype"]
    rows = [",".join(cols)]
    for t in range(70):
        for a in ("1", "2") if t == 0 else ("1",):
            for u in range(24):
                th = u % 2 == 0
                rows.append(",".join([str(t), f"v{t // 2 if t > 65 else t}", a, str(u), "therapist" if th else "client", f"t{t}u{u}",
                                      "therapist_input" if th else "n/a", "SECRETQUALITY", "SECRETSUBTYPE"]))
    path.write_text("\n".join(rows))


def test_annomi_parts_share_no_conversation_and_the_prompt_leaks_nothing(tmp_path=None):
    import pathlib
    import tempfile
    path = pathlib.Path(tempfile.mkdtemp()) / "a.csv"
    _csv(path)
    parts = P.load_annomi(path)
    groups = [{x["group"] for x in v} for v in parts.values()]
    assert not groups[0] & groups[1] and not groups[1] & groups[2] and not groups[0] & groups[2]
    assert "v0" not in set().union(*groups) and [len(g) for g in groups[:2]] == [20, 40]            # v0 has two annotators
    x = parts["learn"][3]
    text = P.annomi_prompt(x, [{"rid": "R1", "text": "RULE"}])
    assert x["gold"] == "Therapist input" and "SECRET" not in text and "RULE" in text and "Annotation guide" not in P.annomi_prompt(x, [])
    assert P.parse_behaviour('{"reason": "r", "label": "therapist input"}') == "Therapist input" and P.parse_behaviour("no") is None


def _call(i, n):
    units = [{"key": f"S{k + 1}", "text": f"s{k}", "ratings": ["Supported"] * 3} for k in range(n)]
    return {"id": f"c{i}", "group": f"q{i}", "item": f"DOCS{i}", "units": units}


def test_lfqa_asks_once_per_answer_and_shows_documents_once():
    items = [{"id": f"c{i}|{k}", "group": f"q{i}", "near": f"c{i}", "gold": "Supported", "call": c, "n": k, "unit": c["units"][k]}
             for i, c in ((i, _call(i, 3)) for i in range(4)) for k in (0, 2)]
    p = P.LFQA()
    reqs = p.requests(items, [])
    assert len(reqs) == 4 and reqs[1][1] == [2, 3]
    raw = json.dumps({"S1": "Supported", "S2": "Not supported", "S3": "Partially supported"})
    assert reqs[1][2](raw) == ["Supported", "Partially supported"]
    text = P.edit_prompt(p, items, ["Not supported"] * 8, [], 1)
    assert all(text.count(f"DOCS{i}") == 1 for i in range(4))
    a, b = P.folds(items)
    assert not {x["group"] for x in a} & {x["group"] for x in b} and len(a) == len(b) == 4


def test_release_measures_only_items_nobody_reviewed():
    parts = {"seed": [{"id": "s"}], **{r: [{"id": f"{r}{i}"} for i in range(4)] for r in debate.ROUNDS}, "holdout": [{"id": "h"}]}
    vs = [{"part": r, "reviewed": [f"{r}0"], "rules": [], "update": {"accepted": None}} for r in debate.ROUNDS]
    _, seen, unseen = P.stalled({"arms": {"a/gate": vs}}, parts, "a")
    assert len(seen) == 6 and len(unseen) == 15 and not {x["id"] for x in seen} & {x["id"] for x in unseen}
    assert "h" not in {x["id"] for x in seen + unseen}


def test_verdict_was_fixed_before_the_run():
    assert [P.verdict(*v) for v in ((.03, .01), (.03, -.01), (.01, -.01))] == ["room", "unclear", "no room"]
