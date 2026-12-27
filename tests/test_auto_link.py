"""Automatic linking of detected books to exact companions."""

import json

import pytest

from src.blueprints.matching_bp import _exact_companion
from src.db.models import Book, DetectedBook

MISTBORN = ("Mistborn: The Final Empire", "Brandon Sanderson")


def _title(audiobook):
    return audiobook["media"]["metadata"]["title"]


@pytest.mark.parametrize(
    ("ebook", "audiobooks", "linked"),
    [
        (("Emily Wilde’s Map", "A. Reader, B. Writer"), {"a": ("Emily Wilde's Map", "B. Writer, A Reader")}, "a"),
        (MISTBORN, {"a": ("Mistborn: The Well of Ascension", "Brandon Sanderson")}, None),
        (("The Other", "K. A. Applegate"), {"a": ("The Other", "Thomas Tryon")}, None),
        (("The Other", ""), {"a": ("The Other", "")}, None),
        (MISTBORN, {"a": MISTBORN, "b": MISTBORN}, None),
    ],
    ids=["punctuation-and-author-order", "same-series", "other-author", "unknown-author", "two-editions"],
)
def test_only_one_exact_title_and_author_is_linked(ebook, audiobooks, linked):
    detected = DetectedBook(
        source="grimmory",
        source_id="default:1:1",
        title=ebook[0],
        author=ebook[1],
        progress_percentage=0.2,
        matches_json=json.dumps(
            [{"source": "abs_audiobook", "abs_id": key, "media_format": "audiobook"} for key in audiobooks]
        ),
    )
    live = {
        key: {"id": key, "media": {"metadata": {"title": title, "authorName": author}}}
        for key, (title, author) in audiobooks.items()
    }

    companion = _exact_companion(detected, live, _title)

    assert (companion or {}).get("abs_id") == linked


def test_undoing_a_link_returns_the_book_to_review_without_linking_it_again(tmp_path):
    from src.db.database_service import DatabaseService

    db = DatabaseService(str(tmp_path / "database.db"))
    db.save_detected_book(DetectedBook(source_id="abs-1", title="Swordheart", progress_percentage=0.9, status="resolved"))
    book = db.save_book(Book(abs_id="abs-1", title="Swordheart"), is_new=True)
    db.mark_auto_linked("abs-1", "abs", book.id)

    db.delete_book(book.id)
    # SQLite may reuse the deleted ID, which must not make this look like an automatic link.
    db.save_book(Book(abs_id="abs-2", title="Another book"), is_new=True)

    assert [detected.source_id for detected in db.get_active_detected_books()] == ["abs-1"]
    assert db.get_auto_linked_titles() == ["Swordheart"]
    assert db.get_auto_linked_books() == []
