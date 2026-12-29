"""Both arms learn from the same releases: which texts are used, what each model reads, and the decision (no API calls)."""
import hashlib
import json
import zipfile

import pytest

from sb import cumulate as M, lineage as L, lineage_speed as V, llm

SECRETS = ("WHYSECRET", "Mayer", "RATINGSECRET", "TITLESECRET", "news_reviews")
LEARN = [[f"news_reviews_{b}{i}" for i in range(6)] for b in range(3)]                          # the last two of each are never needed
MEASURE = [f"news_reviews_m{i}" for i in range(4)]
OPEN = [i for b in LEARN for i in b[:4]] + MEASURE


@pytest.fixture
def data(tmp_path, monkeypatch):
    """Only the texts that step 2 may open exist."""
    path, load = tmp_path / "fake.zip", L.load
    questions = dict(L.CRITERIA.values())
    review = lambda n, i: {"news_id": i, "reviewers": ["Daniel Mayer, MD"], "rating": "RATINGSECRET", "title": "TITLESECRET", "criteria": [
        {"question": questions.get(at, "another question"), "answer": L.LABELS[(n + at) % 2], "explanation": f"WHYSECRET {i} by Dan Mayer"} for at in range(10)]}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("FakeHealth/dataset/reviews/HealthRelease.json", json.dumps([review(n, i) for n, i in enumerate([i for b in LEARN for i in b] + MEASURE)]))
        for i in OPEN:
            z.writestr(f"FakeHealth/dataset/content/HealthRelease/{i}.json", json.dumps({"text": f"BODY-{i[-2:]} text"}))
    monkeypatch.setattr(V, "ROUND", 2)
    monkeypatch.setattr(V, "OUT", tmp_path)
    monkeypatch.setattr(V, "split", lambda: (MEASURE, LEARN))
    monkeypatch.setattr(V, "read_jsonl", lambda p: [])
    monkeypatch.setattr(llm, "total_spent", lambda: 0.0)
    monkeypatch.setattr(L, "load", lambda parts, **how: load(parts, path, **how))
    test = load({"t": MEASURE}, path)["t"]
    rule = lambda r, n: {"rid": r, "text": f"STORY {r} {n}", "items": [], "from": ["stories"]}
    (tmp_path / "lineage_start.json").write_text(json.dumps({
        "items": [{k: x[k] for k in ("id", "group", "gold", "criterion")} for x in test],
        "books": {"lineage": [[rule("R1", n), rule("R2", n), rule("R3", n)] for n in range(3)]},
        "labels": {"none": [L.LABELS[1]] * len(test), **{f"lineage{n}": [L.LABELS[1]] * len(test) for n in range(3)}}}))
    return tmp_path


def _run(data, monkeypatch, right):
    """Every edit helps on the learning releases; on the measured ones an arm in `right` is right once it has learned."""
    asked, prompts = [], {}

    def label(self, project, items, rules, tag):
        asked.append((tag, {x["group"] for x in items}, [r["text"] for r in rules]))
        test = tag.startswith("test/")
        ok = tag.split("/")[1][:-1] in right if test else any(f"LEARNED {tag.split('/')[1][-1]}" in r["text"] for r in rules)
        return [x["gold"] if ok else L.LABELS[1] for x in items]

    def generate(self, project, tag):
        def answer(prompt, step):
            prompts[f"{tag}/{step}"] = prompt
            n = step[5]
            change = [{"op": "revise", "id": "R1", "text": f"LEARNED {n} better", "items": [1, 2]}, {"op": "remove", "id": "R2"}] if tag.startswith("lineage") and n == "1" else []
            return {"edits": change + [{"op": "add", "text": f"LEARNED {n} {tag}", "items": [1, 2]}]}
        return answer
    monkeypatch.setattr(V.SpeedCalls, "label", label)
    monkeypatch.setattr(V.SpeedCalls, "generate", generate)
    V.run(6.0)
    V.report()
    return json.loads((data / "lineage_speed.json").read_text()), asked, prompts


def test_both_arms_learn_from_the_same_releases_and_only_the_start_differs(data, monkeypatch, capsys):
    d, asked, prompts = _run(data, monkeypatch, ("lineage",))
    for n in range(3):
        seen = {a: [(t.split("/", 1)[1], g) for t, g, _ in asked if t.startswith(f"{a}{n}/")] for a in V.ARMS}
        assert seen["lineage"] == seen["empty"] and set().union(*(g for _, g in seen["empty"])) == set(LEARN[n][:4])
        assert [g for t, g in seen["empty"] if t.startswith("round1")][0] == set(LEARN[n][:2])
    tests = [(t, g) for t, g, _ in asked if t.startswith("test/")]
    assert all(g == set(MEASURE) for _, g in tests) and len(tests) == 2 * 3 * 2                 # nothing is asked again for the start
    first = {t: r for t, _, r in asked}
    assert first["lineage1/round1/none"][0] == "(reviewing health news stories) STORY R1 1" and first["empty1/round1/none"] == []
    assert first["test/lineage0/round1"][0].startswith("(reviewing health news stories; reviewing health news releases) LEARNED 1")
    assert "WHYSECRET" not in json.dumps(d) and "BODY" not in json.dumps(d)
    out = capsys.readouterr().out
    assert "-> the lineage stays ahead after 4 releases" in out.replace("after 20", "after 4") and "'revised': 1, 'removed': 1, 'new': 2" in out


def test_the_generator_may_change_carried_rules_and_the_old_instruction_is_gone(data, monkeypatch):
    _, _, prompts = _run(data, monkeypatch, ())
    carried, empty = prompts["lineage0/round1_edit"], prompts["empty0/round1_edit"]
    assert V.CARRIED.strip() in carried and "Do not remove or narrow a rule of another project" not in carried and "STORY R2 0" in carried
    assert V.CARRIED.strip() not in empty and "STORY" not in empty
    for p in prompts.values():
        assert "WHYSECRET" in p and "Mayer" not in p and "RATINGSECRET" not in p and "BODY-m" not in p


def test_the_labeler_never_reads_what_the_experts_wrote(data):
    for part in V.chunks(LEARN[0]):
        for prompt, _, _ in L.Reviews().requests(part, M.view([{"rid": "R1", "text": "rule", "from": ["stories", V.NAME]}])):
            assert "BODY" in prompt and not any(s in prompt for s in SECRETS)


def test_other_projects_keep_the_old_instruction():
    seen = []
    project = L.Reviews()
    items = [{"id": "1|harms", "group": "1", "gold": L.LABELS[0], "criterion": "harms", "text": "t", "why": "w"}]
    M.learn("ttcw", project, [{"rid": "R1", "text": "x", "items": [], "from": ["healthfc"]}], [items], lambda *a: None,
            lambda i, r, t: [L.LABELS[1]] * len(i), lambda prompt, step: seen.append(prompt) or {"edits": []}, 0)
    assert M.SHARED.strip() in seen[0] and M.SHARED not in project.note


def _list(folder, **change):
    s = {"precheck_learn": [["1"], ["2"]], "precheck_test": ["3"], "measure": ["4"], "learn": [["5"], ["6"]], "left_releases": ["7"], "story_learn": [["s1"]],
         "left_out_near_copies": {"8": ["s9"]}, "same_criteria": [1, 2, 3, 6], "other_criteria": [0, 5, 7, 8], **change}
    path = folder / "split.json"
    path.write_text(json.dumps(s))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_release_serves_one_purpose(tmp_path):
    assert V.split(*_list(tmp_path)) == (["4"], [["5"], ["6"]])
    for learn in ([["5"], ["5"]], [["5"], ["4"]], [["5"], ["1"]], [["5"], ["3"]], [["5"], ["7"]], [["5"], ["8"]]):
        with pytest.raises(ValueError):
            V.split(*_list(tmp_path, learn=learn))


@pytest.mark.skipif(not (L.SPLIT.exists() and L.ZIP.exists()), reason="local data")
def test_the_real_items():
    measure, learn = V.split()
    assert len(measure) == 250 and [len(p) for p in learn] == [60] * 3
    for ids in learn:
        rounds = V.chunks(ids)
        assert [len({x["group"] for x in c}) for c in rounds] == [10, 10] and not {x["group"] for c in rounds for x in c} & set(measure)
        for prompt, at, _ in L.Reviews().requests(rounds[0], []):
            assert not any(rounds[0][i]["why"] in prompt or rounds[0][i]["group"] in prompt for i in at if rounds[0][i]["why"])


def test_an_unfinished_run_gives_no_decision(data, monkeypatch, capsys):
    d, *_ = _run(data, monkeypatch, V.ARMS)
    assert "no difference shown" in capsys.readouterr().out
    d["arms"]["empty"][1] = None
    (data / "lineage_speed.json").write_text(json.dumps(d))
    V.report()
    assert "no decision" in capsys.readouterr().out


def test_the_decision_reads_the_two_intervals():
    assert V.decide((.01, .05), (.001, .04)) == ("the lineage stays ahead", "worth more than 20 reviewed releases")
    assert V.decide((-.01, .05), (-.01, .04)) == ("no difference shown", "not told apart from 20 reviewed releases")
    assert V.decide((-.05, -.01), (-.04, -.01)) == ("the carried rules are in the way", "worth less than 20 reviewed releases")
