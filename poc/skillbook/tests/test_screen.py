"""Screening candidate projects: what may enter a prompt, the score, and one build (no API calls, no data files needed)."""
import csv
import json
import pathlib
import tempfile

from sb import screen as S


def _tmp():
    return pathlib.Path(tempfile.mkdtemp())


def test_pubhealth_keeps_fact_checkers_only_and_hides_the_rating():
    path = _tmp() / "train.tsv"
    filler = " ".join(f"word{i}" for i in range(90)) + "."
    row = lambda i, who, label: {"claim_id": i, "claim": f"claim {i}", "explanation": "The secret reason stands here.", "fact_checkers": who, "label": label,
                                 "main_text": f"{filler} We rate this claim False. The secret reason stands here. Last fact."}
    rows = ([row(i, " Ann  Lee ", "true" if i % 2 else "false") for i in range(6)] + [row(10 + i, "Reporter", "true") for i in range(6)]
            + [row(20 + i, "Rare Name", l) for i, l in enumerate(("true", "false"))] + [row(30, "", "false"), row(31, "Ann Lee", "")])
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys(), delimiter="\t"); w.writeheader(); w.writerows(rows)
    p = S.PubHealth()
    items = p.load(path)
    assert [x["id"] for x in items] == [f"pub{i}" for i in range(6)]
    text = p.prompt(items[0], [{"rid": "R1", "text": "RULE"}])
    assert "We rate" not in text and "secret reason" not in text and "Last fact." in text and "RULE" in text
    assert "secret reason" in p.show(items[0], {})                                    # the generator does read it
    assert p.parse('{"reason": "x", "label": "Mixture"}') == "mixture" and p.parse("broken") is None


def _ttcw():
    d, long = _tmp(), " ".join(["word"] * 120)
    (d / "tests.json").write_text(json.dumps([{"ttcw_idx": t, "question": f"Q{t}?", "full_prompt": f"About {t}. Given the story above, LIST"} for t in (1, 2)]))
    (d / "stories.json").write_text(json.dumps([{"story_id": f"{p}_{m}", "content": f"{long} {p}{m}"} for p in range(4) for m in ("A", "B")]
                                               + [{"story_id": "0_Hidden", "content": "link"}]))
    (d / "ann.json").write_text(json.dumps([{"story_id": f"{p}_{m}", "ttcw_idx": t, "binary_verdict": v, "explanation": f"WHY{v}"}
                                            for p in range(4) for m in ("A", "B", "Hidden") for t in (1, 2) for v in ("Yes", "No", "Yes" if t == 1 else "No")]))
    return S.TTCW(d)


def test_ttcw_takes_the_majority_asks_once_per_story_and_splits_by_plot():
    p = _ttcw()
    (x, y, _), (y2, x2, _) = p.builds()
    assert len(x) == len(y) == 8 and not {i["group"] for i in x} & {i["group"] for i in y} and x == x2 and y == y2
    assert {i["gold"] for i in x if i["test"] == 1} == {"Yes"} and not any("Hidden" in i["id"] for i in x + y)
    reqs = p.requests(x, [])
    assert len(reqs) == 4 and "WHY" not in reqs[0][0] and "LIST" not in reqs[0][0]
    assert reqs[1][2]('{"T1": {"label": "yes"}, "T2": {"label": "No"}}') == ["Yes", "No"] and reqs[0][2]("broken") == [None, None]
    assert "WHYYes" in p.show(x[0], {})


def test_balanced_score_gives_nothing_for_always_answering_the_common_label():
    items = [{"gold": "No"}] * 8 + [{"gold": "Yes"}] * 2
    assert abs(S.score(items, ["No"] * 10) - .8) < 1e-9 and abs(S.score(items, ["No"] * 10, True) - .5) < 1e-9


class Plain(S.Single):
    name, instr, labels = "plain", "I", ["a", "b"]


ITEMS = [{"id": str(i), "group": str(i), "gold": "a", "body": f"b{i}", "why": "w"} for i in range(6)]


def _build(right):
    left, names = list(right), []

    def label_all(rules, name):
        k = left.pop(0)
        return ["a"] * k + ["b"] * (6 - k)

    def generate(prompt, name):
        names.append(name)
        return {"edits": [{"op": "add", "text": name, "items": [1, 2]}]}
    return S.build(Plain(), ITEMS, label_all, generate, 1), names


def test_a_build_accepts_repairs_or_gives_up():
    b, names = _build([3, 5])
    assert b["accepted"] == "edit" and names == ["edit"] and [r["text"] for r in b["rules"]] == ["edit"]
    b, names = _build([3, 2, 4])
    assert b["accepted"] == "repair" and [r["text"] for r in b["rules"]] == ["edit", "repair"]
    b, _ = _build([3, 3, 3])
    assert b["rules"] == [] and b["accepted"] is None and b["after"] == b["before"]


def test_gain_is_the_mean_of_the_builds_on_the_same_items():
    d = {"balanced": False, "items": [{"id": i, "group": i, "gold": "a"} for i in "xy"], "none": ["a", "b"],
         "builds": [{"test_ids": ["x", "y"], "labels": ["a", "a"]}, {"test_ids": ["y", "x"], "labels": ["b", "b"]}]}
    assert [r["gain"] for r in S.rows_of(d)] == [-.5, .5]


def test_whole_groups_go_to_one_part():
    items = [{"id": i, "group": f"g{i // 5}"} for i in range(50)]
    a, b = S.take(items, (12, 20))
    assert len(a) == 15 and len(b) == 20 and not {x["group"] for x in a} & {x["group"] for x in b}
