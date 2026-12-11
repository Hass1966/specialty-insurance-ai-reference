import pytest

from specialty_ai.models import Recommendation, Submission

EXPECTED = {
    "S-1001": (Recommendation.QUOTE, True, 9600),
    "S-1002": (Recommendation.REFER, False, 50400),
    "S-1003": (Recommendation.DECLINE, False, None),
    "S-1004": (Recommendation.QUOTE, False, 21600),
    "S-1005": (Recommendation.REFER, False, 42120),
    "S-1006": (Recommendation.DECLINE, False, None),
    "S-1007": (Recommendation.QUOTE, False, 120000),
    "S-1008": (Recommendation.DECLINE, False, None),
    "S-1009": (Recommendation.QUOTE, True, 20000),
    "S-1010": (Recommendation.REFER, False, 42900),
    "S-1011": (Recommendation.QUOTE, True, 16500),
    "S-1012": (Recommendation.REQUEST_INFO, False, None),
}


@pytest.mark.parametrize("sid", sorted(EXPECTED))
def test_every_sample_submission(rules, submissions, sid):
    rec, within, premium = EXPECTED[sid]
    a = rules.assess(Submission.model_validate(submissions[sid]))
    assert a.recommendation == rec
    assert a.within_delegated_authority is within
    assert (a.indication.premium if a.indication else None) == premium


def test_missing_information_names_the_field(rules, submissions):
    a = rules.assess(Submission.model_validate(submissions["S-1012"]))
    assert a.missing_fields == ["annual_fees"]


def test_minimum_premium_applies(rules, submissions):
    tiny = {**submissions["S-1009"], "details": {**submissions["S-1009"]["details"], "annual_revenue": 5_000_000}}
    assert rules.assess(Submission.model_validate(tiny)).indication.premium == 12500
    smaller = {**submissions["S-1011"], "details": {**submissions["S-1011"]["details"], "annual_fees": 100_000}}
    assert rules.assess(Submission.model_validate(smaller)).indication.premium == 2500


@pytest.mark.parametrize("cob,doc", [("marine_cargo", "marine-cargo"), ("commercial_property", "commercial-property"),
                                     ("cyber", "cyber"), ("professional_indemnity", "professional-indemnity")])
def test_rules_file_agrees_with_the_guideline_document(rules, settings, cob, doc):
    """Rules decide from rules.json and the documents are retrieved as evidence, so they must not drift."""
    text = (settings.guidelines_dir / f"{doc}.md").read_text()
    cfg = rules.rules[cob]
    assert f"{cfg['base_rate_pct']:g} percent" in text
    assert f"GBP {cfg['min_deductible']:,}" in text
    assert f"GBP {cfg['max_line']:,}" in text
    for pct in cfg["loads"].values():
        if pct > 2:
            assert f"{pct} percent" in text
