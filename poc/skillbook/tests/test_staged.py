"""Staged human verification (no API calls, no data files)."""
from sb import staged

KS = ["p", "c"]


def _row(ratings, gold, preds=(5, 5), g10=(9, 9), uid=("u", 0)):
    return {"uid": uid, "ratings": ratings, "gold": gold, "preds": dict(zip(KS, preds)), "g10": dict(zip(KS, g10))}


def test_stop_is_lossless_and_needs_a_majority_of_the_items_own_raters():
    assert staged.replay((5, 5, 5), 4, False) == (2, 0)
    lab, acc = staged.replay((5, 5, 4), 4, False)                    # 2 orders of 6 start 5,5; the rest need all three
    assert abs(lab - (2 * 2 + 4 * 3) / 6) < 1e-9 and acc == 0
    assert staged.replay((1, 2, 3), 1, False) == (3, 0)
    assert staged.replay((5, 5, 5, 5, 5), 5, False)[0] == 3          # two of five are not a majority


def test_check_accepts_after_one_agreeing_rater_and_can_be_wrong():
    r = _row([5, 4, 4], 4)
    ai_only, lab, wrong, acc = staged.outcome(r, KS, "check", 9)
    assert ai_only == 0 and abs(acc - 1 / 3) < 1e-9 and abs(wrong - 1 / 3) < 1e-9
    assert abs(lab - (1 + 2 * 2.5) / 3) < 1e-9                       # 4 first: 4,4 stops at 2, 4,5 needs the third
    assert staged.outcome(r, KS, "check", 10)[3] == 0                # grade 9 is below tau 10


def test_gate_needs_the_same_label_and_both_grades():
    assert not staged.gate(_row([5], 5, preds=(5, 4)), KS, 9)
    assert not staged.gate(_row([5], 5, g10=(9, None)), KS, 9)
    assert staged.gate(_row([5], 5), KS, 9)


def test_now_keeps_the_ai_label_at_ten_and_counts_it_as_miss():
    rs = [_row([4, 4, 4], 4, g10=(10, 10)), _row([5, 5, 5], 5)]
    m = staged.summarize(rs, KS, "now")
    assert (m["sent"], m["labels"], m["miss"], m["wrong"]) == (0.5, 1.5, 0.5, 0.5)
    assert staged.summarize(rs, KS, "full")["labels"] == 3 and staged.summarize(rs, KS, "stop")["wrong"] == 0


def test_tau_is_common_and_stops_at_the_first_failing_grade():
    ok = [_row([5, 5, 5], 5, g10=(8, 8))] * 5
    bad = [_row([5, 4, 4], 4, g10=(8, 8))] * 5                       # wrong once it is gated
    assert staged.choose_tau({"a": ok}, KS, "check") == 1
    assert staged.choose_tau({"a": ok, "b": bad}, KS, "check") == 9


def test_random_gate_matches_the_rule_when_every_item_is_gated():
    rs = [_row([5, 4, 4], 4), _row([5, 5, 5], 5)]
    m, q = staged.summarize(rs, KS, "check", 9), staged.random_gate(rs, KS, "check", 9)
    assert abs(m["wrong"] - q["wrong"]) < 1e-9 and abs(m["labels"] - q["labels"]) < 1e-9 and q["gated"] == 2


def test_rest_agreement_leaves_out_the_rater_who_was_asked():
    a = staged.rest_agreement([_row([5, 5, 4], 5)], KS, "check", 9)
    assert a["accepted_then_rest"] == 0.5 and abs(a["rater_rater"] - 1 / 3) < 1e-9


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
