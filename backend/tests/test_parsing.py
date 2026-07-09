"""Curriculum parser tests — deterministic, no LLM."""
from services import parsing


SAMPLE = """Some Fellowship in Widgets   Module No   Module Name   Sub Module Name
Module 1   Foundations
• Intro to widgets
• Widget safety
Module 2   Advanced
• Widget tuning
• Widget scaling
• Widget ops
"""


def test_parses_modules_and_submodules():
    out = parsing.parse_curriculum_text(SAMPLE)
    assert len(out["modules"]) == 2
    m1, m2 = out["modules"]
    assert m1["no"] == 1 and m2["no"] == 2
    assert [s["title"] for s in m1["subs"]] == ["Intro to widgets", "Widget safety"]
    assert len(m2["subs"]) == 3


def test_course_title_strips_column_labels():
    out = parsing.parse_curriculum_text(SAMPLE)
    title = out["course_title"].lower()
    assert "fellowship in widgets" in title
    assert "sub module name" not in title
    assert "module no" not in title


def test_count_bullets():
    assert parsing.count_bullets(SAMPLE) == 5


def test_no_modules_yields_empty():
    out = parsing.parse_curriculum_text("just some prose with no headings")
    assert out["modules"] == []


def test_parser_version_is_int():
    assert isinstance(parsing.PARSER_VERSION, int)
