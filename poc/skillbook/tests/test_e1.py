"""E1 re-analysis pieces and the E2 pair export (no API calls, no model)."""
from sb import e1
from sb.common import T


def _r(preds, g10, gold, lp=0.5):
    return {"uid": ("c", 0), "preds": preds, "g10": g10, "g5": None, "lps": [lp, None, None], "gold": gold}


def test_majority_else_median_follows_the_user_rule():
    assert e1.majority_else_median([4, 4, 2]) == 4          # majority
    assert e1.majority_else_median([1, 3, 5]) == 3          # no majority -> median
    assert e1.majority_else_median([2, 5, None]) == 3.5     # two ratings, no majority -> their median
    assert e1.majority_else_median([None, None]) is None


def test_unanimous_rule_and_cofailure_floor():
    rows = [_r([1, 1, 1], [10, 10, 10], 1),      # unanimous, right
            _r([2, 2, 2], [10, 10, 10], 1),      # unanimous, same wrong label at top grade
            _r([2, 1, 1], [10, 10, 10], 1)]      # disagreement
    keep = lambda r: e1.RULES["unan_all_ge"][1](r, 10)
    assert e1.cells(rows, keep) == {"tk": 1, "ts": 0, "fs": 1, "fk": 1}
    cf = e1.cofail(rows)
    assert abs(cf["beta_same_wrong"] - 1 / 3) < 1e-9 and cf["leak_unanimous_only"] == 0.5


def test_missing_grade_never_keeps():
    r = _r([True, True, True], [10, None, 10], True)
    assert not e1.RULES["unan_sum_ge"][1](r, 3) and not e1.RULES["all_ge"][1](r, 1)


def test_auroc_ties_count_half():
    assert e1.auroc([(True, 2), (False, 1)]) == 1.0
    assert e1.auroc([(True, 1), (False, 1)]) == 0.5
    assert e1.auroc([(True, 1)]) is None


def test_class_gate_opens_only_classes_clean_on_train():
    clean = [_r([False] * 3, [10, 10, 10], False) for _ in range(40)]
    dirty = [_r([True] * 3, [10, 10, 10], True) for _ in range(35)] + [_r([True] * 3, [10, 10, 10], False)] * 5
    data = {"train": {"t": clean + dirty}, "test": {"t": clean}}
    g = e1.class_gate(data)
    assert g["open"]["t"] == ["false"]
    assert g["test"]["t"]["tk"] == 40 and g["train"]["t"]["fk"] == 0


def test_e2_pairs_cover_every_scoring_unit():
    from sb import e2
    from sb.common import DATA, RUNS
    if not (DATA / "data").exists() or not (RUNS / "labels").exists():
        return                                   # needs the local handoff data and saved runs (not in git)
    for task in (T["a2"], T["a1"]):
        uids = {tuple(p["uid"]) for p in e2.pairs(task, "train")}
        rows = e1.rows(task, "train")
        assert {r["uid"] for r in rows} <= uids
        assert all(p["doc"] is not None and p["claim"] for p in e2.pairs(task, "train")[:50])


def test_e2_checker_agreement_follows_the_ai_label():
    from sb import e2
    pos = {"preds": [True] * 3, "mc": 0.9}
    neg = {"preds": [False] * 3, "mc": 0.9}
    assert e2.mc_agree(pos) == 0.9 and abs(e2.mc_agree(neg) - 0.1) < 1e-9
    assert e2.mc_label(pos, 0.98) is False and e2.mc_agree({"preds": [True], "mc": None}) is None
