"""External datasets: gold variants, nominal ties, parsing and value logprobs (no API calls)."""
from math import exp, log

from sb import ext


def test_ordinal_gold_majority_rules_and_half_medians():
    assert ext.ord_gold([3, 3, 1]) == 3                              # more than half
    assert ext.ord_gold([1, 3, 5]) == 3                              # no majority -> median
    assert ext.ord_gold([2, 2, 3, 4], "half") == 2                   # 2 of 4 is not more than half -> median 2.5 -> 2
    assert ext.ord_gold([2, 2, 3, 4], "half", "ceil") == 3
    assert ext.ord_gold([2, 2, 3, 4], "plural") == 2                 # unique most common value
    assert ext.ord_gold([1, 1, 4, 4], "plural", "floor") == 2        # tie for most common -> median 2.5 -> 2
    assert ext.ord_gold([1, 1, 4, 4], "plural", "ceil") == 3
    assert ext.ord_gold([2, 4]) == 3                                 # even median that is a whole number


def test_nominal_ties_strict_lenient_exclude():
    rows = [{"unit": {"ratings": ["Supported", "Partially supported", "Not supported"]}, "preds": ["Supported"]},
            {"unit": {"ratings": ["Supported", "Supported", "Not supported"]}, "preds": ["Supported"]}]
    strict = ext.with_gold(rows, "lfqa", "majority", "strict")
    lenient = ext.with_gold(rows, "lfqa", "majority", "lenient")
    excl = ext.with_gold(rows, "lfqa", "majority", "exclude")
    assert [r["gold"] for r in strict] == ["__tie__", "Supported"]
    assert [r["gold"] for r in lenient] == ["Supported", "Supported"]
    assert len(excl) == 1


def test_parse_turn1_classes_and_scores():
    call = {"units": [{"key": "S1"}, {"key": "S2"}]}
    assert ext.parse1("lfqa", call, '{"S1": "partially", "S2": "Not Supported"}') == ["Partially supported", "Not supported"]
    rate = {"units": [{"key": d} for d in ext.DIMS["helpsteer2"]]}
    out = ext.parse1("helpsteer2", rate, '{"helpfulness": 3, "correctness": 9, "coherence": "4"}')
    assert out == [3, None, 4, None, None]


def test_value_logprob_covers_only_the_value_tokens():
    call = {"units": [{"key": "S1"}]}
    toks = [{"token": '{"S1": "', "logprob": log(0.5)}, {"token": "Not", "logprob": log(0.8)},
            {"token": " factual", "logprob": log(0.9)}, {"token": '"}', "logprob": 0.0}, {"token": "<eos>", "logprob": 0.0}]
    content = '{"S1": "Not factual"}'
    assert abs(ext.value_lp(call, content, toks)[0] - 0.72) < 1e-9
    assert ext.value_lp(call, "different", toks) == [None]


def test_split_is_by_group_and_stable():
    assert ext.group_split("q1") == ext.group_split("q1")
    share = sum(ext.group_split(f"g{i}") == "train" for i in range(5000)) / 5000
    assert 0.17 < share < 0.23


def test_gate_opens_only_groups_clean_on_train():
    def row(dim, pred, gold):
        return {"dim": dim, "preds": [pred] * 3, "g10": [10, 10, 10], "gold": gold}
    train = [row("fluency", 5, 5) for _ in range(40)] + [row("relevance", 3, 3) for _ in range(35)] \
        + [row("relevance", 3, 4) for _ in range(5)]
    (label, grid, keep), opened = ext.gate_method(train)
    assert opened[30] == {("fluency", "5")}
    assert keep(row("fluency", 5, 1), 30) and not keep(row("relevance", 3, 3), 30)
