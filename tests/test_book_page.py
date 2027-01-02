"""Book page: how highlights are grouped and repeated dates are collapsed."""

from datetime import datetime
from types import SimpleNamespace

from src.blueprints.reading_bp import _build_highlights, _one_start_and_finish


def _highlight(id, text, chapter, at):
    return SimpleNamespace(id=id, quote_text=text, content=None, chapter_heading=chapter, highlighted_at=at)


def test_highlights_by_chapter_follow_reading_order():
    rows = [
        _highlight(4, "return visit", "One", datetime(2026, 3, 9)),
        _highlight(3, "later", "Two", datetime(2026, 3, 2)),
        _highlight(1, r"\"first\"", "One", datetime(2026, 3, 1)),
        _highlight(2, "undated", None, None),
    ]

    result = _build_highlights(rows)

    assert [q["text"] for q in result["newest"]] == ["return visit", "later", '"first"', "undated"]
    assert [(c["chapter"], [q["text"] for q in c["quotes"]]) for c in result["chapters"]] == [
        ("One", ['"first"', "return visit"]),
        ("Two", ["later"]),
        ("", ["undated"]),
    ]


def test_repeated_finishes_show_the_recorded_date_and_keep_notes_and_past_reads():
    def entry(id, day, entry=None):
        return SimpleNamespace(id=id, event="finished", entry=entry, created_at=datetime(2026, 3, day))

    past, noted = entry(1, 1), entry(13, 12, "Loved it")
    repeats = [entry(10, 11), entry(11, 10), entry(12, 9)]
    book = SimpleNamespace(started_at="2026-03-05", finished_at="2026-03-10", current_read_start_id=5)

    shown = _one_start_and_finish([noted, *repeats, past], book)

    assert [j.id for j in shown] == [13, 11, 1]
