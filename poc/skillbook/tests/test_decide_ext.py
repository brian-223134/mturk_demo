"""The decision-model check on FRANK and LFQA (no API calls)."""
from sb import debate, decide, decide_ext as de, ext

decide.MODELS = {"a": {"model": "m/a"}, "z": {"model": "m/z"}}
CALL = {"id": "c1", "group": "g", "item": "## Article\ntext\n- [S1] one\n- [S2] two",
        "units": [{"key": "S1", "text": "one", "ratings": ["GOLDMARK"]}, {"key": "S2", "text": "two", "ratings": ["GOLDMARK"]}]}


def test_the_options_are_the_labels_of_the_dataset_and_the_ratings_stay_out():
    for ds in de.DATASETS:
        assert sorted(de.CRITERIA[ds]) == sorted(ext.CLASSES[ds])
        a, b = (de.body("a", ds, CALL, ["RULE"], f) for f in (False, True))
        assert list(a["questions"]) == ["S1", "S2"] and "GOLDMARK" not in str(a) and "[S2]" in a["questions"]["S2"]["instructions"]
        assert list(a["questions"]["S1"]["criteria"]) == list(b["questions"]["S1"]["criteria"])[::-1]


def test_both_orders_are_asked_separately_and_averaged_per_sentence():
    paths, real = [], decide.fetch

    def fetch(b, path, tag, cap, parse, tries=6):
        paths.append(path)
        first = list(b["questions"]["S1"]["criteria"])[0]                     # a model that always likes the first option
        return parse({"answers": {k: {"probabilities": {v: .8 if v == first else .2 for v in de.CRITERIA["frank"]}} for k in ("S1", "S2")}})
    decide.fetch = fetch
    try:
        out = de.one_call("a", "frank", CALL, [], None)
    finally:
        decide.fetch = real
    assert len(set(paths)) == 2 and len(out) == 2 and out[0]["flipped"] and abs(out[0]["p"]["Factual"] - .5) < 1e-9


def test_an_answer_that_skips_a_sentence_is_an_error():
    try:
        de.parse("frank", CALL)({"answers": {"S1": {"probabilities": {"Factual": 1}}}})
        raise AssertionError("a missing sentence was accepted")
    except debate.llm.LLMError:
        pass


def test_folds_keep_an_article_together():
    assert de.fold("same article") == de.fold("same article") and {de.fold(str(i)) for i in range(60)} == set(range(5))
