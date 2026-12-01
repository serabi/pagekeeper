from datetime import datetime

from src.db.database_service import DatabaseService
from src.db.models import Book, BookfusionHighlight


def _highlight(db, book, key, quote, chapter, when=None):
    with db.get_session() as session:
        session.add(BookfusionHighlight(
            "fixture", key, quote, chapter_heading=chapter, highlighted_at=when, matched_book_id=book.id,
        ))


def test_import_preserves_personal_note_and_adopts_verified_legacy_note(client, flask_app, tmp_path):
    db = DatabaseService(str(tmp_path / "bookfusion.db"))
    flask_app.config["database_service"] = db
    book = db.save_book(Book(title="Fixture", abs_id="fixture"))
    when = datetime(2026, 1, 15)
    matching_entry = "📖 Quote\n— Chapter 1"
    personal = db.add_reading_journal(
        book.id, "note", entry=matching_entry, created_at=datetime(2026, 1, 20), abs_id=book.abs_id
    )
    legacy = db.add_reading_journal(book.id, "note", entry=matching_entry, created_at=when, abs_id=book.abs_id)
    previous_highlight = db.add_reading_journal(
        book.id, "highlight", entry="Other quote\n— Chapter 2", created_at=when, abs_id=book.abs_id
    )
    _highlight(db, book, "remote-id", "Quote", "## Chapter 1", when)
    _highlight(db, book, "other-id", "Other quote", "# Chapter 2", when)

    result = client.post("/api/bookfusion/save-journal", json={"abs_id": book.abs_id})
    assert result.get_json() == {"success": True, "saved": 0, "skipped": 2}
    journal = {entry.id: entry for entry in db.get_reading_journal_entries_for_book(book.id)}
    assert journal[personal.id].entry == matching_entry
    assert journal[personal.id].event == "note"
    assert journal[legacy.id].entry == "Quote\n— Chapter 1"
    assert journal[legacy.id].bookfusion_highlight_id == "remote-id"
    assert journal[previous_highlight.id].bookfusion_highlight_id == "other-id"


def test_same_quote_distinct_ids_survive_partial_failure_and_retry(client, flask_app, tmp_path, monkeypatch):
    db = DatabaseService(str(tmp_path / "bookfusion.db"))
    flask_app.config["database_service"] = db
    book = db.save_book(Book(title="Fixture", abs_id="fixture"))
    for key in ("one", "two"):
        _highlight(db, book, key, "Same quote", "Chapter")
    save = db.save_bookfusion_journal_highlight

    def fail_one(book_id, abs_id, source_id, *args, **kwargs):
        if source_id == "two":
            raise RuntimeError("Synthetic failure")
        return save(book_id, abs_id, source_id, *args, **kwargs)

    monkeypatch.setattr(db, "save_bookfusion_journal_highlight", fail_one, raising=False)
    first = client.post("/api/bookfusion/save-journal", json={"abs_id": book.abs_id}).get_json()
    assert first["success"] is False
    assert (first["saved"], first["skipped"]) == (1, 0)
    assert first["failures"][0]["highlight_id"] == "two"
    monkeypatch.setattr(db, "save_bookfusion_journal_highlight", save)
    assert client.post("/api/bookfusion/save-journal", json={"abs_id": book.abs_id}).get_json() == {
        "success": True, "saved": 1, "skipped": 1,
    }
    assert {row.bookfusion_highlight_id for row in db.get_reading_journal_entries_for_book(book.id)} == {"one", "two"}
