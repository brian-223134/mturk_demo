"""Routing rule of the three-model PoC (no API calls): PYTHONPATH=. .venv/bin/python -m pytest -q tests"""
from sb.multi import cells, majority, route


def test_route_all5_needs_every_model_at_5():
    assert route([5, 5, 5])
    assert not route([5, 5, 4])
    assert not route([5, None, 5])          # a missing grade sends the unit to a person


def test_route_single_model_thresholds_use_primary_only():
    assert route([4, 1, 1], "p4") and not route([3, 5, 5], "p4")
    assert route([5, 1, 1], "p5") and not route([4, 5, 5], "p5")


def test_majority_falls_back_to_primary_on_three_way_tie():
    assert majority([3, 4, 4]) == 4
    assert majority([3, 4, 5]) == 3
    assert majority([["a"], ["a"], []]) == ["a"]


def test_cells_count_the_2x2():
    rows = [{"preds": [4, 4, 4], "grades": [5, 5, 5], "gold": 4},   # right, kept
            {"preds": [3, 4, 4], "grades": [5, 5, 5], "gold": 4},   # primary wrong, kept = leak; majority right
            {"preds": [4, 4, 4], "grades": [5, 4, 5], "gold": 4},   # right, sent
            {"preds": [2, 2, 2], "grades": [3, 3, 3], "gold": 4}]   # wrong, sent
    assert cells(rows, "all5") == {"tk": 1, "ts": 1, "fs": 1, "fk": 1}
    assert cells(rows, "all5", "majority") == {"tk": 2, "ts": 1, "fs": 1, "fk": 0}
