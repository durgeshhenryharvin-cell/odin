"""Deterministic validation-gate smoke test (engine `schema.validate`)."""
from schema import validate


def test_validate_returns_report_shape():
    deck = {"title": "T", "sections": []}
    report = validate(deck)
    assert isinstance(report, dict)
    for k in ("ok", "errors", "warnings"):
        assert k in report
    assert isinstance(report["errors"], list)
    assert isinstance(report["warnings"], list)


def test_empty_deck_is_not_ok():
    # a deck with no content slides must fail the density gates
    report = validate({"title": "Empty", "sections": []})
    assert report["ok"] is False
