"""HealthFC parts, debate roles and the rules that keep AI labels (no API calls)."""
import json

from sb import debate, hfc
from sb.debate import DEBATER, JUDGE, PRIMARY

X = {"id": "h1", "group": "u1", "claim": "Does X help?", "evidence": ["X helped in one trial.", "The trial was small."],
     "explanation": "SECRET VERDICT", "gold": "Supported"}
RULES = [{"rid": "R1", "text": "Small trials alone are not enough."}]


def _items():
    """60 single claims, 10 articles with two claims and 5 with three."""
    sizes = [1] * 60 + [2] * 10 + [3] * 5
    return [{"id": f"{g}-{i}", "group": f"u{g}"} for g, n in enumerate(sizes) for i in range(n)]


def test_parts_are_exact_fixed_and_never_share_an_article():
    parts = {"seed": 15, "r1": 20, "holdout": 60}
    a, b = hfc.split(_items(), parts), hfc.split(list(reversed(_items())), parts)
    assert {p: len(v) for p, v in a.items()} == parts
    where = {}
    for p, xs in a.items():
        for x in xs:
            assert where.setdefault(x["group"], p) == p
    assert {p: {x["group"] for x in v} for p, v in a.items()} == {p: {x["group"] for x in v} for p, v in b.items()}


def test_no_role_sees_the_expert_explanation_or_the_gold_label():
    side = {"label": "Supported", "evidence": ["E1"], "argument": "a"}
    y = {**X, "gold": "GOLDMARK"}
    for p in (hfc.label_prompt(y, RULES), hfc.support_prompt(y, "Supported", RULES), hfc.oppose_prompt(y, "Supported", RULES),
              hfc.judge_prompt(y, side, {**side, "label": "Refuted"}, RULES)):
        assert "SECRET" not in p and "GOLDMARK" not in p and "[R1] Small trials" in p and "[E2] The trial was small." in p
    assert "# Annotation guide" not in hfc.label_prompt(X)


def test_the_judge_is_not_told_which_side_defends_the_first_label():
    s, o = {"label": "Supported", "evidence": ["E1"], "argument": "PRO"}, {"label": "Refuted", "evidence": [], "argument": "CON"}
    seen = set()
    for i in range(20):
        p = hfc.judge_prompt({**X, "id": f"h{i}"}, s, o)
        assert "annotator chose" not in p and "supporting side" not in p
        seen.add(p.index("PRO") < p.index("CON"))
    assert seen == {True, False}


def test_replies_are_normalised_and_unknown_evidence_is_dropped():
    r = hfc.parse_label('{"label": "not enough information", "evidence": ["E2", "[E9]", "E1"], "basis": "No studies", "rule": "[R1]"}', X)
    assert (r["label"], r["evidence"], r["basis"], r["rule"]) == ("Not enough information", ["E1", "E2"], "no studies", "R1")
    assert hfc.parse_label("not json", X)["label"] is None and hfc.parse_label('{"label": "maybe"}', X)["label"] is None
    assert hfc.parse_grade('{"confidence": 10}') == 10 and hfc.parse_grade('{"confidence": 11}') is None


def _fake(judge_label="Supported", judge_grade=10, oppose_label="Refuted"):
    """Scripted models. Returns (ask, seen): seen lists (role, model, number of messages)."""
    seen = []

    def ask(key, role, messages):
        seen.append((role, key, len(messages)))
        if role.endswith("_grade"):
            return json.dumps({"confidence": judge_grade if role == "judge_grade" else 9})
        if role in ("support", "oppose"):
            return json.dumps({"label": "Supported" if role == "support" else oppose_label, "evidence": ["E1"], "argument": role})
        return json.dumps({"label": judge_label if role == "judge" else "Supported", "evidence": ["E1"], "basis": "direct result"})
    return ask, seen


def test_flow_uses_one_model_for_both_sides_and_grades_in_a_second_turn():
    ask, seen = _fake()
    r = debate.run_item(ask, X)
    assert [s[:2] for s in seen if s[0] in ("support", "oppose", "judge")] == [("support", DEBATER), ("oppose", DEBATER), ("judge", JUDGE)]
    assert all(n == 3 for role, _, n in seen if role.endswith("_grade")) and r["judge"]["grade"] == 10
    assert debate.score([r])["debate"]["kept"] == 1 and debate.score([r])["both10"]["kept"] == 0


def test_a_debate_that_flips_the_label_doubts_it_or_breaks_its_role_goes_to_the_expert():
    for kw in ({"judge_label": "Refuted"}, {"judge_grade": 9}, {"oppose_label": "Supported"}):
        r = debate.run_item(_fake(**kw)[0], X)
        assert debate.score([r])["debate"]["kept"] == 0
    assert r["judge"] is None                         # the opponent did not oppose: no verdict is taken from that debate


def _rec(gold, labels, bases=("no studies",) * 3, evidence=(["E1"], ["E1"], ["E1", "E2"])):
    keys = list(dict.fromkeys((PRIMARY, DEBATER, JUDGE)))
    return {"gold": gold, "judge": None, "first": {k: {"label": l, "grade": 10, "basis": b, "evidence": e}
                                                  for k, l, b, e in zip(keys, labels, bases, evidence)}}


def test_reason_rule_is_stricter_than_agreement_and_miss_is_over_all_labels():
    S, N = "Supported", "Not enough information"
    rs = [_rec(N, (S, S, S)), _rec(S, (S, S, S), bases=("no studies", "direct result", "no studies")),
          _rec(S, (S, S, S), evidence=(["E1"], ["E2"], ["E1"])), _rec(S, (S, S, N)), _rec(S, (None, None, None))]
    s = debate.score(rs)
    assert (s["agree"]["kept"], s["agree"]["wrong"], s["agree"]["miss"]) == (3, 1, 1 / 5)
    assert (s["reason"]["kept"], s["reason"]["wrong"]) == (1, 1)


def test_cap_reserves_the_cost_of_open_calls():
    spent = [1.0]
    cap = debate.Cap(debate.MAX_CALL_USD * 2, spent=lambda: spent[0])
    with cap.hold():
        with cap.hold():
            try:
                with cap.hold():
                    raise AssertionError("a third open call could pass the cap")
            except debate.CapReached:
                pass
    spent[0] += debate.MAX_CALL_USD * 1.5
    try:
        with cap.hold():
            raise AssertionError("the cap was already used")
    except debate.CapReached:
        pass


def _graded(i, part, grade, wrong):
    r = _rec("Refuted" if wrong else "Supported", ("Supported",) * 3)
    for f in r["first"].values():
        f["grade"] = grade
    return {**r, "id": f"i{i}", "group": f"g{i}", "part": part}


def test_a_round_is_scored_with_the_threshold_of_the_other_rounds():
    """r1 is wrong at 9 and r2 is right there: r2 must be held to 10, although 9 looks safe on r2 itself."""
    r1 = [_graded(i, "r1", 9, True) for i in range(5)] + [_graded(i, "r1", 10, False) for i in range(5, 10)]
    r2 = [_graded(i, "r2", 9, False) for i in range(10, 20)]
    keep = debate.COMPARED["agree"]
    k, taus = debate.held_out(r1 + r2, keep)
    assert taus == {"r1": 9, "r2": 10} and len(k) == 10 and sum(map(debate._wrong, k)) == 5
    assert debate.pick_threshold([_graded(0, "r1", 10, True)], keep) == debate.KEEP_NONE


def test_rounds_never_contain_the_holdout_or_the_seed():
    assert debate.ROUNDS == ["r1", "r2", "r3", "r4", "r5"]


def test_temporary_errors_are_asked_again_but_cut_answers_are_not():
    calls, real = [], debate.llm.chat

    def run(errors):
        calls.clear()

        def chat(*_, **__):
            calls.append(1)
            if len(calls) <= len(errors):
                raise debate.llm.LLMError(errors[len(calls) - 1])
            return "ok", {"cached": False, "usage": {}}
        debate.llm.chat = chat
        try:
            return debate.caller(debate.Cap(1, spent=lambda: 0), "t", [], tries=3)(PRIMARY, "label", [])
        except debate.llm.LLMError:
            return None
        finally:
            debate.llm.chat = real
    assert run(["t: HTTP 429: busy", "t: HTTP 503: down"]) == "ok" and len(calls) == 3
    assert run(["t: cut output (finish=length)"]) is None and len(calls) == 1
    assert run(["t: HTTP 404: no endpoint"]) is None and len(calls) == 1
