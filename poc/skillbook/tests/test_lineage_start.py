"""A carried Playbook before the new project has labels: which texts are used, what each model reads, and the decision (no API calls)."""
import hashlib
import json
import zipfile

import pytest

from sb import lineage as L, lineage_start as A, llm

SECRETS = ("WHYSECRET", "Mayer", "RATINGSECRET", "TITLESECRET", "story_reviews", "news_reviews")
STORIES = [[f"story_reviews_{b}{i}" for i in range(6)] for b in range(3)]
MEASURE = [f"news_reviews_{i}" for i in range(4)]


def _zip(folder):
    """The reviews hold one more text per kind, without content: opening a text of a later step would fail."""
    path = folder / "fake.zip"
    with zipfile.ZipFile(path, "w") as z:
        for kind, ids, sets in (("HealthStory", [i for b in STORIES for i in b], (A.SAME, A.OTHER)), ("HealthRelease", MEASURE, (L.CRITERIA,))):
            questions = {at: q for s in sets for at, q in s.values()}
            review = lambda n, i: {"news_id": i, "reviewers": ["Daniel Mayer, MD"], "rating": "RATINGSECRET", "title": "TITLESECRET", "criteria": [
                {"question": questions.get(at, "another question"), "answer": L.LABELS[(n + at) % 2], "explanation": f"WHYSECRET {i} by Dan Mayer"} for at in range(10)]}
            z.writestr(f"FakeHealth/dataset/reviews/{kind}.json", json.dumps([review(n, i) for n, i in enumerate(ids + ["later"])]))
            for i in ids:
                z.writestr(f"FakeHealth/dataset/content/{kind}/{i}.json", json.dumps({"text": f"BODY-{i[-2:]} text"}))
    return path


@pytest.fixture
def data(tmp_path, monkeypatch):
    path, load = _zip(tmp_path), L.load
    monkeypatch.setattr(A, "ROUND", 2)
    monkeypatch.setattr(A, "OUT", tmp_path)
    monkeypatch.setattr(A, "split", lambda: (MEASURE, STORIES))
    monkeypatch.setattr(A, "read_jsonl", lambda p: [])
    monkeypatch.setattr(llm, "total_spent", lambda: 0.0)
    monkeypatch.setattr(L, "load", lambda parts, **how: load(parts, path, **how))
    rule = lambda p, b: {"rid": "R1", "text": f"OLD {p} {b}", "items": [], "from": [p]}
    (tmp_path / "cumulate.json").write_text(json.dumps({"repeats": {b: {"alone": {p: {"rules": [rule(p, b)]} for p in A.OLD.values()}} for b in "ab"}}))
    return tmp_path


def test_the_labeler_never_reads_what_the_experts_wrote(data):
    for condition, criteria in A.LEARNED.items():
        p, rounds = A.Stories(condition), A.chunks(STORIES[0], condition)
        assert [sorted({x["group"] for x in c}) for c in rounds] == [STORIES[0][:2], STORIES[0][2:4], STORIES[0][4:]]
        for prompt, ids, _ in p.requests(rounds[0], []):
            assert "# News story\nBODY" in prompt and not any(s in prompt for s in SECRETS) and all(q in prompt for _, q in criteria.values())
        shown = p.show(rounds[0][0], {})
        assert "WHYSECRET" in shown and "Mayer" not in shown and "RATINGSECRET" not in shown and shown.startswith("news story 1")
    same, other = ({x["criterion"] for x in A.chunks(STORIES[0], c)[0]} for c in ("lineage", "experts"))
    assert same == set(L.CRITERIA) and not same & other                                          # the lineage has the criteria of the releases


def test_the_generator_gets_the_items_of_a_few_whole_stories(monkeypatch):
    monkeypatch.setattr(A, "SHOWN", 3)
    items = [{"group": str(i // 4), "id": i} for i in range(40)]
    some, preds = A.Stories("lineage").shown_from(items, list(range(40)), 1)
    assert len(some) == 12 and len({x["group"] for x in some}) == 3 and [x["id"] for x in some] == preds
    assert some != A.Stories("lineage").shown_from(items, list(range(40)), 2)[0]


def _list(folder, **change):
    s = {"precheck_learn": [["1"], ["2"]], "precheck_test": ["3"], "measure": ["4"], "learn": [["5"]], "left_releases": ["6"], "story_learn": [["s1"], ["s2"]],
         "left_out_near_copies": {"7": ["s9"]}, "same_criteria": [1, 2, 3, 6], "other_criteria": [0, 5, 7, 8], **change}
    path = folder / "split.json"
    path.write_text(json.dumps(s))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_text_serves_one_purpose(tmp_path):
    assert A.split(*_list(tmp_path)) == (["4"], [["s1"], ["s2"]])
    for change in ({"measure": ["4", "4"]}, {"measure": ["7"]}, {"measure": ["5"]}, {"measure": ["3"]}, {"story_learn": [["s1"], ["s1"]]},
                   {"story_learn": [["s9"], ["s2"]]}, {"same_criteria": [1, 2, 3, 5]}):
        with pytest.raises(ValueError):
            A.split(*_list(tmp_path, **change))


@pytest.mark.skipif(not (L.SPLIT.exists() and L.ZIP.exists()), reason="local data")
def test_the_real_items():
    measure, stories = A.split()
    test, rounds = L.load({"t": measure})["t"], A.chunks(stories[0], "lineage")
    assert len({x["group"] for x in test}) == 250 and [len({x["group"] for x in c}) for c in rounds] == [40, 40, 40]
    for p, items in ((L.Reviews(), test), (A.Stories("lineage"), rounds[0])):
        for prompt, ids, _ in p.requests(items, []):
            assert items[ids[0]]["text"] in prompt and not any(items[i]["why"] in prompt or items[i]["group"] in prompt for i in ids if items[i]["why"])


def _run(data, monkeypatch, right):
    """The learned Playbook works on stories at once; on releases it is right for the conditions in `right`."""
    asked = []

    def label(self, project, items, rules, tag):
        asked.append((tag, {x["group"] for x in items}, [r["text"] for r in rules]))
        ok = any("LEARNED" in r["text"] for r in rules) if project.name != "release" else tag[5:-1] in right
        return [x["gold"] if ok else L.LABELS[1] for x in items]
    monkeypatch.setattr(A.StartCalls, "label", label)
    monkeypatch.setattr(A.StartCalls, "generate", lambda self, project, tag: lambda prompt, step: {"edits": [{"op": "add", "text": f"LEARNED {tag}", "items": [1, 2]}]})
    A.run(8.0)
    A.report()
    return json.loads((data / "lineage_start.json").read_text()), asked


def test_a_run_learns_from_stories_and_measures_every_condition_on_the_same_releases(data, monkeypatch, capsys):
    d, asked = _run(data, monkeypatch, ("lineage", "experts"))
    tests = {t: r for t, g, r in asked if g == set(MEASURE)}
    assert set(tests) == {"test/none"} | {f"test/{c}{n}" for c, k in (("lineage", 3), ("experts", 3), ("domain", 2), ("far", 2)) for n in range(k)}
    assert tests["test/none"] == [] and tests["test/lineage2"] == ["(reviewing health news stories) LEARNED lineage2"]
    assert tests["test/domain1"] == ["(checking health claims against evidence) OLD healthfc b"] and tests["test/far0"] == ["(judging short stories) OLD ttcw a"]
    learned = [(t, g) for t, g, _ in asked if not t.startswith("test/")]
    assert all(g <= set(STORIES[int(t.split("/")[0][-1])]) for t, g in learned) and not any(g & set(MEASURE) for _, g in learned)
    assert "WHYSECRET" not in json.dumps(d) and "BODY" not in json.dumps(d)
    assert "-> the lineage helps; better than a near domain" in capsys.readouterr().out


def test_an_unfinished_run_gives_no_decision(data, monkeypatch, capsys):
    d, _ = _run(data, monkeypatch, ())
    assert "not shown that the lineage helps; not shown to be better" in capsys.readouterr().out
    del d["labels"]["lineage1"]
    (data / "lineage_start.json").write_text(json.dumps(d))
    A.report()
    assert "no decision" in capsys.readouterr().out
    d["books"]["lineage"][1] = []                                                                # a build without a rule answers like no Playbook
    assert A.measured(d, "lineage")[1] == d["labels"]["none"]


def test_the_decision_reads_the_two_intervals():
    assert A.decide((.01, .05), (.001, .04)) == ("the lineage helps", "better than a near domain")
    assert A.decide((-.01, .05), (-.01, .04)) == ("not shown that the lineage helps", "not shown to be better than a near domain")
    assert A.decide((-.05, -.01), (-.01, .04))[0] == "the lineage hurts: stop here"
