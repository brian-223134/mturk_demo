"""Decision models as a check on the AI's label (no API calls)."""
from sb import debate, decide, hfc
from sb.common import PRIMARY

decide.MODELS = {"a": {"model": "m/a"}, "b": {"model": "m/b"}}
X = {"id": "h1", "claim": "Does X help?", "evidence": ["X helped."], "explanation": "SECRET", "gold": "GOLDMARK"}


def test_the_request_has_both_orders_and_never_the_answer():
    one, two = (decide.body("a", X, [{"text": "RULE"}], f) for f in (False, True))
    q = [list(b["questions"]["verdict"]["criteria"]) for b in (one, two)]
    assert q[0] == q[1][::-1] and sorted(q[0]) == sorted(hfc.LABELS)
    assert decide.saved(one) != decide.saved(two)            # a shared cache file would answer the second order with the first
    assert "SECRET" not in str(one) and "GOLDMARK" not in str(one) and one["state"]["annotation_guide"] == ["RULE"]
    assert "annotation_guide" not in str(decide.body("a", X, [], False))


def test_probabilities_are_normalised_and_an_empty_answer_is_an_error():
    p = decide.parse({"answers": {"verdict": {"probabilities": {"Supported": 0.6, "Refuted": 0.2}}}})
    assert abs(p["Supported"] - .75) < 1e-9 and p["Not enough information"] == 0
    try:
        decide.parse({"answers": {}})
        raise AssertionError("an empty answer was accepted")
    except debate.llm.LLMError:
        pass


def _r(i, part, pa, pb, wrong=False):
    dist = lambda v: {"p": {"Supported": v, "Refuted": 1 - v, "Not enough information": 0}, "flipped": False}
    return {"id": i, "part": part, "gold": "Refuted" if wrong else "Supported", "first": {PRIMARY: {"label": "Supported"}},
            "decision": {"a": dist(pa), "b": dist(pb)}}


def test_p_label_is_about_the_ai_label_and_can_be_averaged():
    r = _r("x", "r1", .9, .5)
    assert decide.p_label(r, "a") == .9 and abs(decide.p_label(r, "mean") - .7) < 1e-9


def test_threshold_keeps_the_most_without_passing_the_limit_and_never_splits_a_tie():
    p, every = (lambda r: decide.p_label(r, "a")), (lambda r: True)
    rs = [_r("1", "r1", .9, 0), _r("2", "r1", .8, 0), _r("3", "r1", .7, 0), _r("4", "r1", .7, 0, wrong=True), _r("5", "r1", .6, 0)]
    assert decide.pick(rs, every, p, limit=0) == .8 and decide.pick(rs, every, p, limit=.2) == .6
    assert decide.pick([_r("1", "r1", .9, 0, wrong=True)], every, p, limit=0) > 1


def test_a_round_uses_the_threshold_of_the_other_rounds():
    p, every = (lambda r: decide.p_label(r, "a")), (lambda r: True)
    rs = [_r("1", "r1", .9, 0), _r("2", "r1", .5, 0, wrong=True), _r("3", "r2", .95, 0), _r("4", "r2", .6, 0)]
    assert {r["id"] for r in decide.held_out(rs, every, p)} == {"1", "3"}      # r1 is held to .6 (from r2), r2 to .9 (from r1)


def test_the_confirmed_threshold_needs_the_same_reason_as_well(keys=(PRIMARY, debate.DEBATER, debate.JUDGE)):
    def r(i, p, basis="no studies", wrong=False):
        f = lambda b: {"label": "Supported", "grade": 9, "basis": b, "evidence": ["E1"]}
        return {**_r(i, "r3", p, p, wrong), "first": {k: f(basis if n else "no studies") for n, k in enumerate(keys)}}
    rs = [r("1", .9), r("2", .95, basis="direct result", wrong=True), r("3", .7)]      # 2 is wrong but was never a candidate
    assert decide.thresholds(rs) == (9, .7)
