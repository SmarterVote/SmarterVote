"""Behavioral tests for pipeline_client.agent.patches."""

from unittest.mock import MagicMock

from pipeline_client.agent.patches import _apply_finance_patch


def _log():
    return MagicMock()


def test_apply_finance_patch_updates_donor_and_voting_fields():
    race_json = {"candidates": [{"name": "Jane Doe", "links": []}]}
    patch = {
        "Jane Doe": {
            "donor_summary": "Raised $2M mostly from small donors.",
            "donor_source_url": "https://fec.gov/x",
            "donor_sources": [{"url": "https://fec.gov/x"}],
            "voting_summary": "Voted yes on X.",
            "voting_source_url": "https://congress.gov/y",
            "links": [{"url": "https://fec.gov/x"}, {"url": "https://new-link.com"}],
        }
    }

    _apply_finance_patch(race_json, patch, _log())

    candidate = race_json["candidates"][0]
    assert candidate["donor_summary"] == "Raised $2M mostly from small donors."
    assert candidate["donor_source_url"] == "https://fec.gov/x"
    assert candidate["donor_sources"] == [{"url": "https://fec.gov/x"}]
    assert candidate["voting_summary"] == "Voted yes on X."
    assert candidate["voting_source_url"] == "https://congress.gov/y"
    urls = {lnk["url"] for lnk in candidate["links"]}
    assert urls == {"https://fec.gov/x", "https://new-link.com"}


def test_apply_finance_patch_skips_unknown_candidate_and_non_dict_entries():
    race_json = {"candidates": [{"name": "Jane Doe"}]}
    patch = {"Unknown": {"donor_summary": "x"}, "Jane Doe": "not-a-dict"}

    _apply_finance_patch(race_json, patch, _log())

    assert "donor_summary" not in race_json["candidates"][0]


def test_apply_finance_patch_ignores_falsy_string_fields():
    race_json = {"candidates": [{"name": "Jane Doe", "donor_summary": "existing"}]}
    patch = {"Jane Doe": {"donor_summary": "", "voting_summary": None}}

    _apply_finance_patch(race_json, patch, _log())

    assert race_json["candidates"][0]["donor_summary"] == "existing"
    assert "voting_summary" not in race_json["candidates"][0]


def test_apply_finance_patch_warns_when_no_candidate_matches():
    log = _log()
    race_json = {"candidates": [{"name": "Jane Doe"}]}

    _apply_finance_patch(race_json, {"Jane Q. Doe": {"donor_summary": "Raised $1M."}}, log)

    assert "donor_summary" not in race_json["candidates"][0]
    level, message = log.call_args.args
    assert level == "warning"
    assert "updated 0 candidates" in message and "Jane Q. Doe" in message


def test_apply_finance_patch_logs_info_when_candidates_updated():
    log = _log()
    _apply_finance_patch({"candidates": [{"name": "Jane Doe"}]}, {"Jane Doe": {"donor_summary": "x"}}, log)
    assert log.call_args.args[0] == "info"


def test_finance_patch_matches_names_case_insensitively_and_rejects_non_strings():
    race = {"candidates": [{"name": "Jane Doe"}, {"name": "John Roe"}]}
    _apply_finance_patch(
        race,
        {
            "JANE DOE": {"donor_summary": "  Raised $1.2M, mostly small donors.  ", "voting_summary": {"bad": 1}},
            "john roe": {"donor_summary": "DRAFT", "voting_summary": "   ", "donor_source_url": 42},
        },
        lambda *_a, **_kw: None,
    )

    jane, john = race["candidates"]
    assert jane["donor_summary"] == "Raised $1.2M, mostly small donors."
    assert "voting_summary" not in jane
    assert "donor_summary" not in john and "voting_summary" not in john
    assert "donor_source_url" not in john
