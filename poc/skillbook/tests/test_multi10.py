"""1-10 confidence parsing and tau choice (no API calls)."""
from sb.multi10 import _loose, _g, cells, choose_tau, leak, turn2, RUBRIC10


def test_loose_reads_two_digits():
    assert _loose('{"confidence": 10', "confidence") == "10"
    assert _loose('{"Atomic fact1": 9, "Atomic fact10": 4', "Atomic fact1") == "9"
    assert _g("10") == 10 and _g(11) is None and _g("x") is None


def test_all_three_at_or_above_tau_and_missing_grade_sends():
    rows = [{"preds": [1, 1, 1], "grades": [10, 9, 9], "gold": 1},
            {"preds": [2, 1, 1], "grades": [9, 9, 9], "gold": 1},
            {"preds": [1, 1, 1], "grades": [10, None, 10], "gold": 1}]
    assert cells(rows, 9) == {"tk": 1, "ts": 1, "fs": 0, "fk": 1}
    assert cells(rows, 10) == {"tk": 0, "ts": 2, "fs": 1, "fk": 0}
    assert leak(cells(rows, 10)) is None


def test_choose_tau_is_lowest_tau_meeting_target_in_every_task():
    ok = {"tk": 200, "ts": 0, "fs": 0, "fk": 1}       # 0.5%
    bad = {"tk": 90, "ts": 0, "fs": 0, "fk": 10}      # 10%
    none = {"tk": 0, "ts": 5, "fs": 5, "fk": 0}
    by_task = {"a": {t: (bad if t < 9 else ok) for t in range(1, 11)},
               "b": {t: (bad if t < 8 else none) for t in range(1, 11)}}
    assert choose_tau(by_task) == 9
    assert choose_tau({"a": {t: bad for t in range(1, 11)}}) is None


def test_rubric_text_has_ten_levels_and_absence_cap():
    assert all(f"\n{n} - " in "\n" + RUBRIC10 for n in range(1, 11))
    assert "is never 10" in RUBRIC10
