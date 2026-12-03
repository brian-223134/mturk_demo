"""Candidate labeler beside the three configured ones (no API calls)."""
from sb import cand, ext, multi, multi10


def _row(gold, preds, g10):
    ks = ("p", "a", "c")
    return {"gold": gold, "preds": dict(zip(ks, preds)), "g10": dict(zip(ks, g10))}


ROWS = [_row(1, (1, 1, 1), (10, 10, 10)), _row(1, (2, 2, 2), (10, 10, 9)), _row(1, (2, 2, 1), (10, 9, 10)),
        _row(1, (1, 1, 1), (10, None, 10)), _row(1, (1, 1, 2), (9, 10, 10))]


def test_filter_needs_10_from_every_labeler_in_the_set_and_scores_the_primary_label():
    f = cand.filter_table(ROWS, ["p", "a", "c"])
    assert set(f) == {"p", "p+a", "p+c", "p+a+c"}
    assert (f["p"]["kept"], f["p"]["wrong"]) == (4, 2)
    assert (f["p+a"]["kept"], f["p+a"]["wrong"]) == (2, 1)          # a missing grade is not a 10
    assert (f["p+c"]["kept"], f["p+c"]["wrong"]) == (3, 1)
    assert (f["p+a+c"]["kept"], f["p+a+c"]["wrong"]) == (1, 0)
    assert f["p"]["miss"] == 2 / 5                                   # over all labels, not over the kept ones


def test_alone_scores_the_labelers_own_label():
    a = cand.alone_table(ROWS, ["p", "a", "c"])
    assert a["a"]["no_grade"] == 1 and a["c"]["share10"] == 4 / 5 and a["c"]["miss"] == 1 / 5


def test_candidate_never_joins_the_scored_labelers_and_is_compared_on_train():
    before = list(multi.KEYS)
    saved = dict(cand._MODELS)
    cand._MODELS["candidates"] = {"zz": {"model": "x/y", "provider": {"order": ["z"]}}}
    cond = ext.COND
    try:
        cfg = cand.register("zz")
        assert cfg["reasoning"] == {"enabled": False} and cfg["temperature"] == 0
        assert multi.KEYS == multi10.KEYS == ext.KEYS == before and "zz" in multi10.SETTINGS
        assert cand.SPLIT == "train" and cand.TAU == 10
    finally:
        for s in (multi.MODELS, multi10.SETTINGS, ext.SETTINGS):
            s.pop("zz", None)
        cand._MODELS.clear(); cand._MODELS.update(saved)
        ext.COND = cond


def test_join_gives_no_label_and_no_grade_when_the_candidate_has_no_answer():
    n = len(multi.KEYS)
    r = {"uid": ("c", 0), "gold": 1, "preds": [1] * n, "g10": [10] * n}
    out = cand._join([r], "zz", {})[0]
    assert out["preds"]["zz"] is None and out["g10"]["zz"] is None and out["g10"][multi.KEYS[0]] == 10


def test_final_cells_use_the_primary_label_and_send_missing_grades():
    c = cand.final_cells(ROWS, ["p", "a"])
    assert c == {"tk": 1, "ts": 2, "fs": 1, "fk": 1}                 # row 3 grade 9, row 4 no grade, row 5 primary at 9
    assert cand.final_cells(ROWS, ["p", "c"]) == {"tk": 2, "ts": 1, "fs": 1, "fk": 1}
