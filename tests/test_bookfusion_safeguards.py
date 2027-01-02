"""Keep a reader's position and credentials scoped to the chosen edition and service."""

import os
from zipfile import ZipFile

import pytest
from test_bookfusion_library import library

from src.db.database_service import DatabaseService
from src.db.models import Book, KosyncDocument
from src.utils.config_loader import ConfigLoader


def test_saved_anonymous_calibre_does_not_inherit_startup_credentials(tmp_path, monkeypatch):
    db = DatabaseService(str(tmp_path / "settings.db"))
    try:
        db.set_settings({"CALIBRE_URL": "https://new.example", "CALIBRE_USERNAME": "", "CALIBRE_PASSWORD": ""})
        monkeypatch.setenv("CALIBRE_URL", "https://old.example")
        monkeypatch.setenv("CALIBRE_USERNAME", "reader")
        monkeypatch.setenv("CALIBRE_PASSWORD", "old-password")
        ConfigLoader.load_settings(db)
        assert [os.environ[key] for key in ("CALIBRE_URL", "CALIBRE_USERNAME", "CALIBRE_PASSWORD")] == [
            "https://new.example",
            "",
            "",
        ]
    finally:
        db.db_manager.close()


@pytest.mark.parametrize("namesake", ["local", "other-library", "both-available", "changed-file"])
def test_upload_respects_the_saved_source_and_content(library, tmp_path, monkeypatch, namesake):
    web, events, db = library
    doc_id = "0" * 32 if namesake == "changed-file" else "winter"
    book = db.save_book(
        Book(title="Winter", author="A Writer", abs_id="audio", ebook_filename="winter.epub", kosync_doc_id=doc_id)
    )
    if namesake != "changed-file":
        db.save_kosync_document(KosyncDocument(doc_id, grimmory_id="2:8:42", linked_book_id=book.id))
    if namesake != "both-available":
        monkeypatch.setenv("GRIMMORY_2_ENABLED", "false")
    if namesake in ("local", "changed-file"):
        root = tmp_path / "books"
        root.mkdir(exist_ok=True)
        with ZipFile(root / "winter.epub", "w") as epub:
            epub.writestr("title.xhtml", "Other edition")
    response = web.post("/api/bookfusion/upload", json={"abs_id": book.id})
    if namesake == "both-available":
        assert response.status_code == 200
        assert events.files == [b"<p>Winter two</p>"]
    else:
        assert response.status_code == 409
        assert events.files == []
        assert db.get_bookfusion_book_by_book_id(book.id) is None
