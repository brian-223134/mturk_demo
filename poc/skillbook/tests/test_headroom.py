"""Check of the next tasks: which items are asked, how answers on clinical notes are read and counted (no API calls)."""
from sb import headroom as H


def item(calc, i, score=True, typo=False, group=None):
    return {"id": f"{calc}{i}", "calc": calc, "group": group or f"{calc}{i}", "score": score, "typo": typo}


def note(i, error, corrected, gold=2):
    return {"id": f"n{i}", "sentences": "0 a\n1 b\n2 c", "type": "diagnosis", "gold": gold, "error": error, "corrected": corrected}


def test_only_scores_that_were_never_learned_are_asked_and_no_note_is_known():
    train = {"New": [item("New", i, typo=i == 0, group="same" if i in (1, 2) else None) for i in range(60)], "Old": [item("Old", i) for i in range(60)],
             "Rare": [item("Rare", i) for i in range(16)], "Eq": [item("Eq", i, score=False) for i in range(60)]}
    test = {c: [item(c, 3)] for c in train}
    for seed in range(5):
        got = H.score_items(train, test, avoid={"New4"}, learned=["Old"], seed=seed)
        groups = [x["group"] for x in got]
        assert {x["calc"] for x in got} == {"New"} and len(got) == H.SCORE_ITEMS == len(set(groups)) and not {"New0", "New3", "New4"} & set(groups)


def test_a_correction_counts_when_it_has_the_words_the_expert_put_in():
    n = note(1, "The cause is Haemophilus influenzae.", "The cause is Streptococcus pneumoniae.")
    assert H.put_in(n) == ("streptococcus", "pneumoniae")
    assert H.same_fix(n, "Streptococcus pneumoniae was the cause.") and not H.same_fix(n, "The cause is Klebsiella pneumoniae.") and not H.same_fix(n, None)
    again, other = note(2, "Likely E. coli.", "Likely Streptococcus pneumoniae."), note(3, "Give aspirin.", "Give heparin.")
    assert H.comes_back(n, [n, again, other]) and not H.comes_back(other, [n, again, other])


def test_answers_on_notes_are_read_even_when_the_json_is_broken():
    assert H.parse_note('{"reason": "r", "sentence": "3", "corrected": "c"}') == {"reason": "r", "sentence": 3, "corrected": "c"}
    assert H.parse_note('{"reason": "a "quoted" word", "sentence": -1, "corrected": ""}')["sentence"] == -1 and H.parse_note("no idea")["sentence"] is None
