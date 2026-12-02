"""Miss-rate criterion and method choice (no API calls)."""
from sb import select_miss as S
from sb.common import T


def _c(tk, ts, fs, fk):
    return {"tk": tk, "ts": ts, "fs": fs, "fk": fk}


def test_miss_is_red_cell_over_all_units():
    assert S.miss(_c(90, 0, 5, 5)) == 0.05
    assert S.miss(_c(0, 0, 0, 0)) is None


def test_task_scope_needs_every_task_and_dataset_scope_pools():
    big = _c(900, 0, 0, 5)          # 0.5%
    small = _c(80, 0, 18, 2)        # 2%
    cells = {T["a2"]: big, T["a1"]: small,
             T["a3"]: big, T["b3"]: _c(0, 10, 0, 0)}
    assert not S.meets(cells, "task")
    assert S.meets(cells, "dataset")          # dataset A pooled: 12 / 2000 = 0.6%


def test_pick_prefers_lowest_train_leak_among_methods_meeting_the_criterion():
    res = {"a": {"tau": 9, "train": {"t": _c(1000, 0, 0, 20)}},
           "b": {"tau": 10, "train": {"t": _c(500, 500, 0, 0)}},
           "c": {"tau": None},
           "d": {"tau": 10, "train": {"t": _c(3, 997, 0, 0)}}}   # keeps 3 labels: 0% leak, but a wide bound
    assert S.pick(res) == "b"
    assert S.wilson_upper(0, 3) > S.wilson_upper(0, 500)
    assert S.pick({"c": {"tau": None}}) is None


def test_missing_checker_score_passes_only_outside_dataset_a():
    assert S._mc_ok({"task": T["b3"], "mc": None, "preds": [3]}, 0.5)
    assert not S._mc_ok({"task": T["a2"], "mc": None, "preds": [True]}, 0.5)
    assert S._mc_ok({"task": T["a2"], "mc": 0.99, "preds": [True]}, 0.98)
