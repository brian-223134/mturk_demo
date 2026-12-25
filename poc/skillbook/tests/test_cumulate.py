"""One Playbook per project against a carried one: origins of rules, what a stage sees, and the comparisons (no API calls)."""
import json

from sb import cumulate as M, projects

RULE = lambda i, text, *frm: {"rid": f"R{i}", "text": text, "items": [], "from": list(frm)}
ADD = lambda t: {"op": "add", "text": t, "items": [1, 2]}


def test_rules_remember_the_projects_they_came_from():
    old = [RULE(1, "x", "healthfc"), RULE(2, "y", "healthfc")]
    new = M.tagger("ttcw")(old, [{**old[0]}, {**old[1], "text": "y2"}, {"rid": "R3", "text": "z", "items": []}])
    assert [r["from"] for r in new] == [["healthfc"], ["healthfc", "ttcw"], ["ttcw"]] and old[1]["from"] == ["healthfc"]
    assert M.view(new)[1]["text"] == f"({M.ABOUT['healthfc']}; {M.ABOUT['ttcw']}) y2" and new[1]["text"] == "y2"


class Plain(projects.Project):
    instr = "INSTRUCTIONS"


def _items(name, n):
    return [{"id": f"{name}{i}", "group": f"{name}{i}", "gold": "a", "body": f"body {name}{i}"} for i in range(n)]


def _stage(start, answers):
    """answers: does the Playbook raise the score in rounds 1..3?"""
    prompts, measured, left = [], [], list(answers)

    def label(items, rules, tag):
        n = 4 if tag.endswith("none") else (5 if left[int(tag[5]) - 1] else 3)
        return ["a"] * n + ["b"] * (len(items) - n)

    def generate(prompt, name):
        prompts.append((name, prompt))
        return {"edits": [ADD(f"rule {name}")]}

    def measure(rules, tag):
        measured.append((tag, [r["text"] for r in rules]))
        return [tag]
    chunks = [_items(c, 8) for c in "xyz"]
    return M.learn("ttcw", Plain(), start, chunks, measure, label, generate, 0), prompts, measured


def test_a_stage_measures_before_any_review_and_learns_from_all_reviewed_items():
    out, prompts, measured = _stage([], [True, False, True])
    assert [t for t, _ in measured] == ["round0", "round1", "round2", "round3"] and measured[0][1] == []
    assert measured[1][1] == measured[2][1] == ["rule round1_edit"] and len(measured[3][1]) == 2                    # round 2 changed nothing
    assert [l["n_seen"] for l in out["log"]] == [8, 16, 24] and [l["accepted"] for l in out["log"]] == ["edit", None, "edit"]
    assert all(r["from"] == ["ttcw"] for r in out["rules"]) and "body y" not in prompts[0][1] and "shared by several" not in prompts[0][1]


def test_a_carried_playbook_is_in_the_prompt_and_the_generator_is_told():
    out, prompts, measured = _stage([RULE(1, "OLD", "healthfc")], [True, True, True])
    assert measured[0][1] == ["OLD"] and f"[R1] ({M.ABOUT['healthfc']}) OLD" in prompts[0][1] and "shared by several" in prompts[0][1]
    assert Plain().note == "" and [r["from"] for r in out["rules"]][:2] == [["healthfc"], ["ttcw"]]


def test_every_project_takes_every_place_once():
    assert all(sorted(o[i] for o in M.ORDERS) == sorted(M.ORDERS[0]) for i in range(3))


def _result(end):
    """Per project alone: 1 of 2 right at the end; carried: `end` labels. No Playbook: 0 of 2 right."""
    items = [{"id": "1", "group": "1", "gold": "Yes"}, {"id": "2", "group": "2", "gold": "No"}]
    alone = {n: {"curve": [["No", "Yes"], ["Yes", "Yes"], ["Yes", "Yes"], ["Yes", "Yes"]], "log": [], "rules": []} for n in M.ORDERS[0]}
    orders = {"-".join(o): [{"project": o[0], **alone[o[0]], "earlier": {}}]
              + [{"project": n, "curve": [["Yes", "Yes"], end, end, end], "log": [], "rules": [], "earlier": {q: ["No", "Yes"] for q in o[:i + 1]}}
                 for i, n in enumerate(o[1:], 1)] for o in M.ORDERS}
    return json.loads(json.dumps({"items": {n: {"a": items} for n in M.ORDERS[0]}, "repeats": {"a": {"alone": alone, "orders": orders}}}))


def test_comparisons_use_the_right_sides():
    r = _result(["Yes", "No"])
    c = M.comparisons(r)
    assert len(c["end"]) == 6 and M.mean_of(c["end"]) == .5 and M.mean_of(c["start"]) == .5 and M.mean_of(c["growth"]) == .5
    back = M.retention(r)                                                              # two earlier projects per order, all forgotten
    assert len(back) == 6 and M.mean_of(back) < 0
    assert M.interval(M.comparisons(_result(["Yes", "Yes"]))["end"]) == (0, 0)
    assert [M.verdict(*v) for v in ((.01, .02), (-.02, -.01), (-.01, .01))] == ["accumulation helps", "accumulation hurts", "no difference shown"]


def test_own_rules_only_is_compared_with_all_rules_and_with_per_project():
    rules = [RULE(1, "x", "healthfc"), RULE(2, "y", "ttcw"), RULE(3, "z", "healthfc", "ttcw")]
    assert [r["rid"] for r in M.own_rules(rules, "ttcw")] == ["R2", "R3"] and M.own_rules(rules, "faithbench") == []
    r = _result(["Yes", "Yes"])                                                        # all rules and per project: 1 of 2 right
    labels = {"a": {"-".join(o): {n: ["Yes", "No"] for n in o[1:]} for o in M.ORDERS}}
    c = M.own_comparisons(r, labels)
    assert {k: (len(v), M.mean_of(v)) for k, v in c.items()} == {"recovered": (6, .5), "remaining": (6, .5)}


def test_own_run_labels_the_same_items_with_the_projects_own_rules(tmp_path, monkeypatch):
    r = _result(["Yes", "Yes"])
    for stages in r["repeats"]["a"]["orders"].values():
        for st in stages:
            st["rules"] = [RULE(1, "other", *(n for n in M.ORDERS[0] if n != st["project"])), RULE(2, "mine", st["project"])]
    (tmp_path / "cumulate.json").write_text(json.dumps(r))
    monkeypatch.setattr(M, "OUT", tmp_path)
    monkeypatch.setattr(M, "read_jsonl", lambda path: [])
    monkeypatch.setattr(M, "load", lambda: {n: (n, {"a": ([], r["items"][n]["a"])}) for n in M.ORDERS[0]})
    seen = []
    monkeypatch.setattr(M.OwnCalls, "label", lambda self, p, items, rules, tag: seen.append([x["text"] for x in rules]) or ["Yes"] * len(items))
    M.run_own(.1)
    assert len(seen) == 6 and all(len(s) == 1 and s[0].endswith(") mine") for s in seen)
    assert json.loads((tmp_path / "cumulate_own.json").read_text())["labels"]["a"]["-".join(M.ORDERS[0])]["ttcw"] == ["Yes", "Yes"]
