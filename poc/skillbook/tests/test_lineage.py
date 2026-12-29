"""Room for a Playbook on news releases: what each model reads, which releases are used, and the decision (no API calls)."""
import hashlib
import json
import zipfile

import pytest

from sb import lineage as L, llm

NAMES, SECRETS = ["Daniel Mayer, MD", "Sue Stone"], ("WHYSECRET", "Mayer", "Stone", "RATINGSECRET", "TITLESECRET", "SUMMARYSECRET", "news_reviews")
PARTS = {"a": ["news_reviews_0", "news_reviews_1"], "b": ["news_reviews_2"], "test": ["news_reviews_3", "news_reviews_4"]}


def _zip(folder, question=None):
    """Six reviews; the last one belongs to a later step and has no text, so reading it would fail."""
    def review(n):
        criteria = [{"question": "another question", "answer": "Satisfactory", "explanation": "OTHERSECRET"} for _ in range(10)]
        for k, (at, q) in enumerate(L.CRITERIA.values()):
            criteria[at] = {"question": (question or q) + " ", "answer": ["Satisfactory", "Not Satisfactory", "Not Satisfactory", "Not Applicable"][(n + k) % 4],
                            "explanation": f"WHYSECRET {n}. Reviewer Dan Mayer, MD, says no.  Stone fruit is fine."}
        return {"news_id": f"news_reviews_{n}", "criteria": criteria, "reviewers": NAMES, "rating": "RATINGSECRET", "title": "TITLESECRET", "summary": "SUMMARYSECRET"}
    path = folder / "fake.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("FakeHealth/dataset/reviews/HealthRelease.json", json.dumps([review(n) for n in range(6)]))
        for n in range(5):
            z.writestr(f"FakeHealth/dataset/content/HealthRelease/news_reviews_{n}.json", json.dumps({"text": f"BODY{n} text", "title": "TITLESECRET"}))
    return path


def test_the_labeler_reads_the_text_and_the_questions_only(tmp_path):
    data, p = L.load(PARTS, _zip(tmp_path)), L.Releases()
    reqs = p.requests(data["a"], [{"rid": "R1", "text": "RULE"}])
    assert len(reqs) == 2 and "BODY0" in reqs[0][0] and "BODY1" not in reqs[0][0] and "RULE" in reqs[0][0]
    for part in PARTS:
        for prompt, ids, _ in p.requests(data[part], []):
            assert not any(s in prompt for s in (*SECRETS, "OTHERSECRET")) and all(q in prompt for _, q in L.CRITERIA.values()) and "guide" not in prompt
            other = [{**x, "gold": "x", "why": "y"} for x in data[part]]                         # neither the experts' label nor their reason changes it
            assert prompt in [r[0] for r in p.requests(other, [])]


def test_not_applicable_is_left_out_and_the_answers_go_to_their_question(tmp_path):
    data, p = L.load(PARTS, _zip(tmp_path)), L.Releases()
    first = [x for x in data["a"] if x["group"] == "news_reviews_0"]
    assert [(x["criterion"], x["gold"]) for x in first] == [("benefits", "Satisfactory"), ("harms", "Not Satisfactory"), ("evidence", "Not Satisfactory")]
    parse = p.requests(first, [])[0][2]
    say = {"alternatives": {"label": "Satisfactory"}, "evidence": {"label": "not satisfactory"}, "harms": "?", "benefits": {"label": "Satisfactory"}}
    assert parse(json.dumps({**say, "harms": {}})) == ["Satisfactory", None, "Not Satisfactory"] and parse(json.dumps(say)) == parse("broken") == [None] * 3
    with pytest.raises(ValueError):
        L.load(PARTS, _zip(tmp_path, "Is it new?"))


def test_the_generator_reads_the_reasons_without_the_names_and_each_text_once(tmp_path):
    x, y = L.load(PARTS, _zip(tmp_path))["a"][:2]
    seen, p = {}, L.Releases()
    a, b = p.show(x, seen), p.show(y, seen)
    assert "BODY0" in a and "BODY0" not in b and "as shown before" in b and "WHYSECRET" in a and CRIT(x) in a and CRIT(y) in b
    assert "Mayer" not in a and "Stone fruit is fine" in a and not any(s in a for s in ("RATINGSECRET", "TITLESECRET", "SUMMARYSECRET"))


CRIT = lambda x: L.CRITERIA[x["criterion"]][1]


def _split(folder, **change):
    s = {"precheck_learn": [["1"], ["2"]], "precheck_test": ["3"], "measure": ["4"], "learn": [["5"]], "left_releases": ["6"], **change}
    path = folder / "split.json"
    path.write_text(json.dumps(s))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_release_serves_one_purpose_and_the_list_is_the_fixed_one(tmp_path):
    assert L.split(*_split(tmp_path)) == {"a": ["1"], "b": ["2"], "test": ["3"]}
    for change in ({"precheck_test": ["3", "1"]}, {"precheck_learn": [["1"], ["1"]]}, {"measure": ["3"]}, {"learn": [["2"]]}):
        with pytest.raises(ValueError, match="two purposes"):
            L.split(*_split(tmp_path, **change))
    with pytest.raises(ValueError, match="fixed list"):
        L.split(_split(tmp_path)[0])


@pytest.mark.skipif(not (L.SPLIT.exists() and L.ZIP.exists()), reason="local data")
def test_the_real_items():
    parts = L.split()
    data, p = L.load(parts), L.Releases()
    groups = {k: {x["group"] for x in v} for k, v in data.items()}
    assert [len(groups[k]) for k in ("a", "b", "test")] == [20, 20, 80] and not (groups["a"] | groups["b"]) & groups["test"] and not groups["a"] & groups["b"]
    for items in data.values():
        for prompt, ids, _ in p.requests(items, []):
            assert items[ids[0]]["text"] in prompt and not any(items[i]["why"] in prompt or items[i]["group"] in prompt for i in ids)


def test_a_run_learns_twice_and_measures_the_same_releases(tmp_path, monkeypatch):
    path = _zip(tmp_path)
    (tmp_path / "cumulate.json").write_text(json.dumps({"repeats": {b: {"alone": {"ttcw": {"rules": [{"rid": "R1", "text": f"STORY {b}"}]}}} for b in "ab"}}))
    load, asked = L.load, []
    monkeypatch.setattr(L, "OUT", tmp_path)
    monkeypatch.setattr(L, "read_jsonl", lambda p: [])
    monkeypatch.setattr(L, "split", lambda: PARTS)
    monkeypatch.setattr(L, "load", lambda parts: load(parts, path))
    monkeypatch.setattr(llm, "total_spent", lambda: 0.0)

    def label(self, project, items, rules, tag):
        asked.append((tag, {x["group"] for x in items}, [r["text"] for r in rules]))
        return [x["gold"] if any("LEARNED" in r["text"] for r in rules) else "Not Satisfactory" for x in items]
    monkeypatch.setattr(L.LineageCalls, "label", label)
    monkeypatch.setattr(L.LineageCalls, "generate", lambda self, project, tag: lambda prompt, step: {"edits": [{"op": "add", "text": f"LEARNED {tag}", "items": [1, 2]}]})
    L.run(1.0)
    d = json.loads((tmp_path / "lineage.json").read_text())
    tests = [(t, r) for t, g, r in asked if g == set(PARTS["test"])]
    assert tests == [("test/none", []), ("test/a", ["LEARNED a"]), ("test/b", ["LEARNED b"]), ("test/unrelated-a", ["STORY a"]), ("test/unrelated-b", ["STORY b"])]
    assert all(g <= set(PARTS[t[0]]) for t, g, _ in asked if t[:2] in ("a/", "b/")) and [b["accepted"] for b in d["builds"]] == ["edit", "edit"]
    assert "WHYSECRET" not in json.dumps(d) and "BODY" not in json.dumps(d)
    rows = L.screen.rows_of(d)
    assert sum(r["gain"] for r in rows) / len(rows) == pytest.approx(.5)                          # always "Not Satisfactory" finds one label of two
    L.report()


def test_two_points_are_enough_and_less_is_not():
    assert L.go_on(.02) and L.go_on(.05) and not L.go_on(.0199) and not L.go_on(-.03)
