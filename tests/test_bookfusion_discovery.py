import pytest

from src.api.bookfusion_client import BookFusionClient
from src.db.database_service import DatabaseService
from src.db.models import Book, BookfusionBook
from src.services.suggestion_service import SuggestionService


@pytest.fixture
def database(tmp_path):
    db = DatabaseService(str(tmp_path / "books.db"))
    try:
        yield db
    finally:
        db.db_manager.close()


def test_background_candidates_leave_manual_scan_idle(database, monkeypatch):
    monkeypatch.setenv("BOOKFUSION_ENABLED", "true")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    database.save_bookfusion_book(BookfusionBook(bookfusion_id="bf-1", title="Example"))
    service = SuggestionService(database, None, None, None, None, None)
    candidates = service._build_library_candidates(service._get_bookfusion_context())
    assert [candidate["source_key"] for candidate in candidates] == ["bookfusion:bf-1"]
    assert service.get_rescan_status()["phase"] == "idle"


def test_disabled_catalog_skips_saved_books(database, monkeypatch):
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    database.save_bookfusion_book(BookfusionBook(bookfusion_id="bf-1", title="Example"))
    service = SuggestionService(database, None, None, None, None, None)
    assert service.rescan_library_suggestions()["bookfusion_catalog"] is False


def test_disabled_integration_withholds_saved_keys(monkeypatch):
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    monkeypatch.setenv("BOOKFUSION_UPLOAD_API_KEY", "example")
    client = BookFusionClient()
    assert (client.highlights_api_key, client.upload_api_key) == ("", "")


@pytest.mark.parametrize("catalog_id", ["bf-1", "book-bf-1"])
def test_full_sync_attaches_new_highlights_only_to_linked_books(database, catalog_id):
    book = database.save_book(Book(abs_id="audio", title="Example"))
    database.save_bookfusion_book(BookfusionBook(bookfusion_id=catalog_id, title="Example", matched_book_id=book.id))
    pages = [
        {"type": "book", "id": key, "filename": "Example.md", "highlights": [{"id": key, "content": "Excerpt"}]}
        for key in ("bf-1", "bf-2")
    ]
    BookFusionClient()._process_highlight_pages(pages, database, save_books=False)
    highlights = database.get_bookfusion_highlights_for_book_by_book_id(book.id)
    assert [highlight.highlight_id for highlight in highlights] == ["bf-1"]


def test_discovery_does_not_offer_already_linked_books(database, monkeypatch):
    monkeypatch.setenv("BOOKFUSION_ENABLED", "true")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    book = database.save_book(Book(abs_id="audio", title="Example"))
    database.save_bookfusion_book(BookfusionBook(bookfusion_id="bf-1", title="Example", matched_book_id=book.id))
    service = SuggestionService(database, None, None, None, None, None)
    assert service._build_library_candidates(service._get_bookfusion_context()) == []


def test_disabled_integration_leaves_unmatched_highlights_alone(database, monkeypatch):
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    database.save_bookfusion_highlights(
        [{"bookfusion_book_id": "bf-1", "highlight_id": "quote", "book_title": "Example", "content": "Excerpt"}]
    )
    book = database.save_book(Book(abs_id="audio", title="Example"), is_new=True)
    assert database.get_bookfusion_highlights_for_book_by_book_id(book.id) == []


def test_disabled_book_page_keeps_local_import_without_refresh(database, monkeypatch, tmp_path):
    from pathlib import Path

    from flask import Flask

    from src.app_template_context import inject_global_vars
    from src.blueprints.bookfusion_bp import bookfusion_bp
    from src.blueprints.reading_bp import reading_bp
    from src.utils.di_container import Container
    from src.utils.markdown import render_markdown_markup, sanitize_html

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BOOKFUSION_ENABLED", "false")
    monkeypatch.setenv("BOOKFUSION_API_KEY", "example")
    container = Container()
    container.database_service.override(database)
    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
    app.config.update(TESTING=True, container=container, database_service=database, abs_service=container.abs_service())
    app.context_processor(inject_global_vars)
    app.jinja_env.filters.update(markdown=render_markdown_markup, sanitize_html=sanitize_html)
    app.register_blueprint(reading_bp)
    app.register_blueprint(bookfusion_bp)
    book = database.save_book(Book(abs_id=None, title="Example", ebook_filename="example.epub", sync_mode="ebook_only"))
    database.save_bookfusion_highlights(
        [{"bookfusion_book_id": "bf-1", "highlight_id": "quote", "book_title": "Example", "content": "Excerpt"}]
    )
    database.save_bookfusion_book(BookfusionBook(bookfusion_id="bf-1", title="Example", matched_book_id=book.id))
    database.link_bookfusion_highlights_by_book_id("bf-1", book.id)
    client = app.test_client()
    page = client.get(f"/reading/book/{book.id}").text
    assert 'data-action="save-highlights"' in page
    assert 'id="bf-refresh-highlights-btn"' not in page
    response = client.post("/api/bookfusion/save-journal", json={"abs_id": book.id})
    assert response.json["saved"] == 1


def test_legacy_upload_key_enables_settings_toggle(monkeypatch):
    from src.app_template_context import _get_bool

    monkeypatch.delenv("BOOKFUSION_ENABLED", raising=False)
    monkeypatch.delenv("BOOKFUSION_API_KEY", raising=False)
    monkeypatch.setenv("BOOKFUSION_UPLOAD_API_KEY", "example")
    assert _get_bool("BOOKFUSION_ENABLED") is True
