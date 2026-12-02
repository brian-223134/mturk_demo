"""Cross-dataset transfer of routing rules (no API calls, synthetic rows)."""
from sb import generalize as G


def _r(pred, gold, g10, lp=0.5):
    """Three labelers agreeing on pred, all with grade g10."""
    return {"preds": [pred] * 3, "gold": gold, "g10": [g10] * 3, "lps": [lp] * 3}


def _ds(n_ok10, n_bad10, n_bad9):
    rows = [_r(1, 1, 10) for _ in range(n_ok10)] + [_r(1, 0, 10) for _ in range(n_bad10)]
    rows += [_r(1, 0, 9) for _ in range(n_bad9)] + [_r(1, 1, 5) for _ in range(100)]
    return {"train": rows, "test": rows}


def test_choose_needs_every_dataset_and_lodo_leaves_the_target_out():
    ms = {"p_g10_ge": G.methods()["p_g10_ge"]}
    clean = _ds(400, 0, 0)
    noisy = _ds(100, 50, 0)            # grade 10 is wrong 1 in 3 -> 50 / 250 = 20% miss at tau 10
    data = {"clean": clean, "noisy": noisy}
    picked, taus = G.choose({"clean": clean["train"], "noisy": noisy["train"]}, ms)
    assert picked is None and taus["p_g10_ge"] is None
    lodo = G.run_scheme(data, ms, lambda d: [x for x in data if x != d])
    assert lodo["noisy"]["chosen_on"] == ["clean"]
    assert lodo["noisy"]["methods"]["p_g10_ge"]["tau"] == 1          # clean keeps everything
    assert lodo["noisy"]["methods"]["p_g10_ge"]["test"]["miss"] == 50 / 250


def test_transfer_applies_the_source_rule_to_every_target():
    ms = {"p_g10_ge": G.methods()["p_g10_ge"]}
    data = {"a": _ds(400, 0, 20), "b": _ds(400, 30, 0)}
    own = G.run_scheme(data, ms, lambda d: [d])
    assert own["a"]["methods"]["p_g10_ge"]["tau"] == 10              # grade 9 is wrong in a
    tr = G.transfer(data, ms, own)
    assert tr["a"]["rule"] == ["p_g10_ge", 10]
    assert tr["a"]["targets"]["b"]["fk"] == 30                       # a's rule leaks b's wrong 10s
    assert "b" not in tr                                             # b meets 1% at no tau


def test_calib_counts_errors_by_primary_grade():
    rows = [_r(1, 1, 10), _r(1, 0, 10), _r(1, 0, 9), {"preds": [1, 0, 1], "gold": 1, "g10": [9, 9, 9]}]
    c = G.calib(rows)
    assert c["primary"][10] == {"n": 2, "err": 1}
    assert c["primary"][9] == {"n": 2, "err": 1}
    assert c["unanimous"][9] == {"n": 1, "err": 1}
