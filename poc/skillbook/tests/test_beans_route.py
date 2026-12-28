"""Which photos the AI keeps, when a grade is asked, and how the share is judged (no API calls)."""
import json

from sb import beans as B, beans_route as R


def test_only_photos_that_no_earlier_step_used():
    files = {c: [f"train/{c}/{i}.jpg" for i in range(10)] for c in B.LABELS}
    used = [f"train/{c}/{i}.jpg" for c in B.LABELS for i in range(4)]
    items = R.unused(files, used)
    assert len(items) == 18 and not {x["path"] for x in items} & set(used) and {x["fold"] for x in items} == set(range(R.FOLDS))


def replies(labels, grades, asked):
    def ask(key, role, messages):
        asked.append((key, role, len(messages)))
        i = R.B.LABELERS.index(key)
        return json.dumps({"label": labels[i]} if role == "label" else {"confidence": grades[i]})
    return ask


def test_a_grade_is_asked_only_when_it_can_matter():
    first = [{"role": "user", "content": "photo"}]
    asked = []
    assert R.label_and_grade(replies(("healthy", "bean_rust"), (10, 10), asked), first)["grades"] == [None, None] and len(asked) == 2
    asked.clear()
    got = R.label_and_grade(replies(("healthy", "healthy"), (10, 5), asked), first)
    assert got["grades"] == [None, 5] and not R.keeps(got, 7) and len(asked) == 3
    asked.clear()
    got = R.label_and_grade(replies(("healthy", "healthy"), (10, 9), asked), first)
    assert got["grades"] == [10, 9] and R.keeps(got, 9) and not R.keeps(got, 10) and asked[-1] == (R.MAIN, "grade", 3)
    assert "exact words or marks" in R.GRADE


def photos(n):
    return [{"id": f"r{i}", "fold": i % R.FOLDS, "gold": "healthy"} for i in range(n)]


def answer(label, grade):
    return {"labels": [label, label], "grades": [grade, grade]}


def test_the_threshold_comes_from_the_other_folds_and_keeps_miss_low():
    items = photos(200)
    safe = [answer("healthy", 10 if i % 2 else 9) for i in range(200)]
    assert set(R.pick(items, safe).values()) == {9}                       # 7, 8 and 9 keep the same photos: the strictest one
    risky = [answer("healthy", 10) if i % 2 else answer("bean_rust" if i % 10 < 4 else "healthy", 9) for i in range(200)]
    assert set(R.pick(items, risky).values()) == {10} and sum(w for _, w in R.outcome(items, risky, R.pick(items, risky))) == 0
    assert set(R.pick(items, [answer("bean_rust", 10)] * 200).values()) == {11}


def test_more_kept_counts_only_when_it_is_safe():
    few, many = [(i < 20, False) for i in range(200)], [(i < 80, False) for i in range(200)]
    d, lo, hi = R.difference([many, many], [few])
    assert abs(d - .3) < 1e-9 and 0 < lo < d < hi
    assert R.verdict(lo, hi, [0, .005]) == "the AI keeps more" and R.verdict(lo, hi, [0, .01]) == "keeps more, but not safely"
    assert R.verdict(-.2, -.1, [0, 0]) == "keeps less" and R.verdict(-.1, .1, [0, 0]) == "not shown"
    assert .007 < R.upper(0, 455) < .009 and .02 < R.upper(4, 455) < .025
