"""Keep a reader's position and credentials scoped to the chosen edition and service."""

import os
from zipfile import ZipFile

import pytest
from test_bookfusion_library import library
from test_bookfusion_progress import ROOT, ebook_only, linked, local_edition, reader, services
from test_settings_repository_encryption import encryption_key

from src.db.database_service import DatabaseService
from src.db.models import Book, KosyncDocument
from src.services.reading_service import ReadingService
from src.sync_manager import _merge_audio_handoffs
from src.utils.config_loader import ConfigLoader


def test_handoff_only_fills_missing_or_lagging_audiobookshelf_progress():
    audio = {"playing": {"currentTime": 710}, "lagging": {"currentTime": 210}, "done": {"isFinished": True}}
    _merge_audio_handoffs(audio, {item: {"currentTime": 405} for item in (*audio, "new")})
    assert audio == {
        "playing": {"currentTime": 710},
        "lagging": {"currentTime": 405},
        "new": {"currentTime": 405},
        "done": {"isFinished": True},
    }


def test_reopening_the_same_passage_does_not_echo_the_audio_offset(linked, services, monkeypatch):
    monkeypatch.setenv("ABS_PROGRESS_OFFSET_SECONDS", "30")
    services.position = {"percentage": 78, "cfi": "epubcfi(/6/4[part2]!/4/2[snow],/3:4,/3:8)"}
    linked.manager.sync_cycle(linked.book.id)
    assert services.audio_updates == [435]
    services.time = 435.25
    services.position = {"percentage": 77.9584, "cfi": "epubcfi(/6/4!/4/2/3:4)"}
    linked.manager.sync_cycle(linked.book.id)
    assert services.writes == []
    assert services.audio_updates == [435]
    assert linked.db.get_bookfusion_progress_link(linked.book.id).last_error is None


@pytest.mark.parametrize("offset", ["", "nan"])
def test_unusable_audio_offset_defaults_to_the_aligned_time(linked, services, monkeypatch, offset):
    monkeypatch.setenv("ABS_PROGRESS_OFFSET_SECONDS", offset)
    services.position = {"percentage": 78, "cfi": "epubcfi(/6/4!/4/2/3:4)"}
    linked.manager.sync_cycle(linked.book.id)
    assert services.audio_updates == [405]
    assert linked.db.get_bookfusion_progress_link(linked.book.id).last_error is None


def test_listening_within_the_same_character_keeps_the_reader_in_place(linked, services):
    services.position = {"percentage": 78, "cfi": "epubcfi(/6/4!/4/2/3:4)"}
    services.time = 407
    linked.manager.sync_cycle(linked.book.id)
    assert services.writes == []
    assert services.audio_updates == []
    assert linked.db.get_bookfusion_progress_link(linked.book.id).last_error is None


def test_ebook_reopen_with_recalculated_percentage_preserves_activity(ebook_only, services):
    book_id = ebook_only.book.id
    services.position = {"percentage": 27.5, "cfi": "epubcfi(/6/2!/4/2/1:3)"}
    ebook_only.manager.sync_cycle(book_id)
    previous = ebook_only.db.get_state(book_id, "bookfusion")
    services.position = {"percentage": 27.5416, "cfi": "epubcfi(/6/2!/4/2[snow]/1:3)"}
    ebook_only.manager.sync_cycle(book_id)
    current = ebook_only.db.get_state(book_id, "bookfusion")
    assert current.last_updated == previous.last_updated
    assert current.percentage == 0.275
    assert ebook_only.db.get_bookfusion_progress_link(book_id).last_error is None


@pytest.mark.parametrize(
    "location, seconds",
    [({"cfi": "epubcfi(/6/4!/4/2/3:4)"}, 405), ({"chapter_index": 1, "page_position_in_book": 0.70}, 399.6)],
)
def test_stale_percentage_cannot_complete_audio_midway_through_the_book(linked, services, location, seconds):
    book_id = linked.book.id
    services.position = {"percentage": 99.1, **location}
    linked.manager.sync_cycle(book_id)
    assert services.audio_updates == [seconds]
    container = linked.container
    assert container.reading_date_service().auto_complete_finished_books(container) == {"completed": 0, "errors": 0}
    assert ReadingService.max_progress(linked.db.get_states_for_book(book_id)) == pytest.approx(seconds / 1000)
    assert not any(method == "PATCH" for method, _, _ in services.requests)
    previous = linked.db.get_state(book_id, "bookfusion")
    linked.manager.sync_cycle(book_id)
    assert linked.db.get_state(book_id, "bookfusion").last_updated == previous.last_updated


def test_pairing_a_device_preserves_the_confirmed_bookfusion_edition(ebook_only, services):
    book = ebook_only.book
    book.kosync_doc_id = "a" * 32
    ebook_only.db.save_book(book)
    services.position = {"percentage": 34}
    ebook_only.manager.sync_cycle(book.id)
    assert ebook_only.db.get_bookfusion_progress_link(book.id).last_error is None
    assert ebook_only.db.get_state(book.id, "bookfusion").percentage == 0.34


def test_saved_anonymous_calibre_does_not_inherit_startup_credentials(tmp_path, monkeypatch, encryption_key):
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


@pytest.mark.parametrize("action", ["unlink", "disconnect"])
def test_detaching_ebook_keeps_only_local_reading_progress(ebook_only, services, action):
    book_id = ebook_only.book.id
    services.position = {"percentage": 45}
    ebook_only.manager.sync_cycle(book_id)
    path = ebook_only.url + "/unlink" if action == "unlink" else ROOT + "/disconnect"
    assert ebook_only.web.post(path).status_code == 200
    services.position = {"percentage": 75}
    ebook_only.manager.sync_cycle(book_id)
    assert ebook_only.db.get_bookfusion_progress_link(book_id) is None
    assert ReadingService.max_progress(ebook_only.db.get_states_for_book(book_id)) == 0.45


@pytest.mark.parametrize("source", ["abs", "grimmory", "grimmory-after-unlink"])
def test_adding_audio_cannot_finish_it_from_an_ebook_position(ebook_only, services, monkeypatch, source):
    book_id = ebook_only.book.id
    services.position = {"percentage": 100}
    ebook_only.manager.sync_cycle(book_id)
    container = ebook_only.container
    if source == "abs":
        monkeypatch.setenv("ABS_ENABLED", "true")
        book = ebook_only.db.attach_audiobook_to_book(
            book_id, None, "audio", {"sync_mode": "audiobook", "duration": 1000, "status": "active"}
        )
    else:
        if source == "grimmory-after-unlink":
            assert ebook_only.web.post(ebook_only.url + "/unlink").status_code == 200
        book = ebook_only.db.get_book_by_id(book_id)
        book.kosync_doc_id = container.ebook_parser().get_kosync_id(ebook_only.epub)
        book.grimmory_audio_source_id = "default:8:73"
        book.sync_mode = "audiobook"
        book = ebook_only.db.save_book_with_kosync_ownership(book)
    assert container.reading_date_service().auto_complete_finished_books(container)["completed"] == 0
    assert ebook_only.db.get_book_by_id(book.id).status == "active"
    assert ebook_only.db.get_bookfusion_progress_link(book.id) is None
    assert not any(method == "PATCH" for method, _, _ in services.requests)


@pytest.mark.parametrize("namesake", ["local", "other-library", "both-available"])
def test_upload_respects_the_saved_source_and_content(library, tmp_path, monkeypatch, namesake):
    web, events, db = library
    book = db.save_book(
        Book(title="Winter", author="A Writer", abs_id="audio", ebook_filename="winter.epub", kosync_doc_id="winter")
    )
    db.save_kosync_document(KosyncDocument("winter", grimmory_id="2:8:42", linked_book_id=book.id))
    if namesake != "both-available":
        monkeypatch.setenv("GRIMMORY_2_ENABLED", "false")
    if namesake == "local":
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


@pytest.mark.parametrize("source", ["device", "filesystem", "linked-edition"])
def test_upload_checks_the_library_copy_independently_of_device_ids(library, tmp_path, source):
    web, events, db = library
    doc_id = None if source == "linked-edition" else "0" * 32
    book = db.save_book(
        Book(title="Winter", author="A Writer", abs_id="audio", ebook_filename="winter.epub", kosync_doc_id=doc_id)
    )
    if doc_id:
        doc = KosyncDocument(doc_id, filename=book.ebook_filename, linked_book_id=book.id)
        if source == "filesystem":
            doc.source = "filesystem"
        db.save_kosync_document(doc)
    else:
        db.link_bookfusion_progress(book, "73", book.title, "a" * 64)
    root = tmp_path / "books"
    root.mkdir(exist_ok=True)
    with ZipFile(root / book.ebook_filename, "w") as epub:
        epub.writestr("title.xhtml", "Library copy")
    response = web.post("/api/bookfusion/upload", json={"abs_id": book.id})
    if source == "device":
        assert response.status_code == 200
        assert events.files == [b"Library copy"]
    else:
        assert response.status_code == 409
        assert events.files == []
