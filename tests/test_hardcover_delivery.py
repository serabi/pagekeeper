"""Local bookshelf, an isolated database and a simulated external Hardcover account."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.api.hardcover_client import HardcoverClient
from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails, KosyncDocument, State
from src.services.hardcover_service import HardcoverService
from src.services.reading_date_service import ReadingDateService
from src.services.reading_service import ReadingService
from src.services.reading_stats_service import ReadingStatsService
from src.sync_clients.hardcover_sync_client import HardcoverSyncClient
from src.sync_manager import SyncManager


@pytest.fixture
def shelf(tmp_path):
    db = DatabaseService(tmp_path / "reading.db")
    book = db.save_book(Book(title="The Lighthouse", author="A. Writer", sync_mode="ebook_only", status="active"))
    db.save_hardcover_details(HardcoverDetails(
        book_id=book.id, hardcover_book_id="21", hardcover_edition_id="5", hardcover_pages=320,
        hardcover_user_book_id=10, hardcover_status_id=2,
    ))
    api = Mock(spec=HardcoverClient)
    api.is_configured.return_value = True
    api.get_user_id.return_value = 42
    api.find_user_book.return_value = {"id": 10, "status_id": 2, "user_book_reads": []}
    api.update_progress.return_value = {"success": True, "read_id": 31}
    api.update_status.side_effect = lambda book_id, status, edition: {"id": 10, "status_id": status}
    service = HardcoverService(api, db)
    client = HardcoverSyncClient(service)
    container = SimpleNamespace(
        sync_clients=lambda: {"Hardcover": client},
        hardcover_service=lambda: service,
        reading_date_service=lambda: ReadingDateService(db, api, None),
    )
    yield db, book, api, container
    db.db_manager.close()


def test_rejected_status_stays_visible_until_an_unchanged_poll_recovers(shelf):
    db, book, api, container = shelf
    api.update_status.side_effect = [None, {"id": 10, "status_id": 4}]
    result = ReadingService(db).update_status(book.id, "paused", container)

    assert db.get_book_by_id(book.id).status == "paused"
    assert db.get_hardcover_details(book.id).hardcover_status_id == 2
    assert result["hardcover_pending"]
    entries, _ = db.get_hardcover_sync_logs(action="status_update")
    assert not entries[0].success

    manager = SyncManager(database_service=db, sync_clients=container.sync_clients())
    manager.sync_cycle()
    assert db.get_hardcover_details(book.id).hardcover_status_id == 4
    assert not db.get_hardcover_details(book.id).has_pending_sync
    assert api.update_status.call_count == 2


def test_manual_progress_supersedes_failed_progress_and_retries_without_a_reader(shelf):
    db, book, api, container = shelf
    api.update_progress.side_effect = [None, TimeoutError(), {"success": True, "read_id": 32}]
    reading = ReadingService(db)
    reading.set_progress(book.id, 0.7, container)
    result = reading.set_progress(book.id, 0.25, container)
    assert db.get_state(book.id, "manual").percentage == 0.25
    assert result["hardcover_pending"]
    manager = SyncManager(database_service=db, sync_clients=container.sync_clients())
    assert db.get_state(book.id, "hardcover") is None

    manager.sync_cycle()
    manager.sync_cycle()
    assert db.get_state(book.id, "hardcover").percentage == 0.25
    assert [call.args[1] for call in api.update_progress.call_args_list] == [224, 80, 80]


def test_manual_percentage_skips_missing_abs_locators_but_completion_targets_both_items(shelf, monkeypatch):
    from src.sync_clients.abs_ebook_sync_client import ABSEbookSyncClient
    from src.sync_clients.abs_sync_client import ABSSyncClient

    monkeypatch.setenv("SYNC_ABS_EBOOK", "true")
    db, _, api, container = shelf
    book = db.save_book(Book(
        title="The Lighthouse", abs_id="audio", ebook_item_id="ebook", status="active", sync_mode="audiobook",
    ))
    db.save_hardcover_details(HardcoverDetails(
        book_id=book.id, hardcover_book_id="21", hardcover_audio_edition_id="6", hardcover_audio_seconds=1800,
        hardcover_user_book_id=10, hardcover_status_id=2,
    ))
    abs_api = Mock()
    abs_api.mark_finished.side_effect = lambda item: item == "ebook"
    clients = {
        "ABS": ABSSyncClient(abs_api, None, None),
        "ABSEbook": ABSEbookSyncClient(abs_api, None),
        **container.sync_clients(),
    }
    container.sync_clients = lambda: clients
    reading = ReadingService(db)

    result = reading.set_progress(book.id, 0.25, container)
    assert not result.get("failed_clients")
    assert db.get_state(book.id, "manual").percentage == 0.25
    assert db.get_state(book.id, "hardcover").percentage == 0.25
    abs_api.update_progress.assert_not_called()
    abs_api.update_ebook_progress.assert_not_called()

    result = reading.mark_complete_with_sync(book.id, container)
    assert result["failed_clients"] == ["ABS"]
    assert db.get_state(book.id, "absebook").percentage == 1
    assert db.get_state(book.id, "abs") is None


def test_manual_progress_reports_rejection_only_for_the_grimmory_instance_with_the_book(shelf):
    from src.sync_clients.grimmory_sync_client import GrimmorySyncClient

    db, book, api, container = shelf
    book.ebook_filename = "cached.epub"
    book.original_ebook_filename = "The Lighthouse.epub"
    db.save_book(book)
    primary, second = Mock(), Mock()
    primary.find_book_by_filename.return_value = None
    second.find_book_by_filename.return_value = {"id": 42}
    primary.update_progress.return_value = second.update_progress.return_value = False
    clients = {
        "Grimmory": GrimmorySyncClient(primary, None),
        "Grimmory2": GrimmorySyncClient(second, None, "Grimmory2"),
        **container.sync_clients(),
    }
    container.sync_clients = lambda: clients

    result = ReadingService(db).set_progress(book.id, 0.35, container)

    assert result["failed_clients"] == ["Grimmory2"]
    primary.update_progress.assert_not_called()
    assert second.update_progress.call_args.args[:2] == ("The Lighthouse.epub", 0.35)
    assert db.get_state(book.id, "hardcover").percentage == 0.35

    second.update_progress.return_value = True
    assert ReadingService(db).mark_complete_with_sync(book.id, container)["success"]
    api.get_latest_read.return_value = {"id": 31, "finished_at": "2025-01-10"}
    api.create_read_with_dates.return_value = 32
    manager = SyncManager(database_service=db, sync_clients=clients)
    result = manager.progress_reset_service.start_reread(book.id)
    assert result["success"] and not result.get("failed_clients")
    primary.update_progress.assert_not_called()
    assert second.update_progress.call_args.args[:2] == ("The Lighthouse.epub", 0.0)


def test_completion_failure_is_local_until_retry_after_restart(shelf, tmp_path):
    db, book, api, container = shelf
    api.update_progress.return_value = None
    result = ReadingService(db).mark_complete_with_sync(book.id, container)

    assert db.get_book_by_id(book.id).status == "completed"
    assert db.get_state(book.id, "hardcover") is None
    assert result["hardcover_pending"]
    api.update_progress.return_value = {"success": True, "read_id": 33}
    restarted = DatabaseService(tmp_path / "reading.db")
    try:
        client = HardcoverSyncClient(HardcoverService(api, restarted))
        manager = SyncManager(database_service=restarted, sync_clients={"Hardcover": client})
        assert restarted.get_state(book.id, "hardcover") is None
        manager.sync_cycle()
        assert restarted.get_state(book.id, "hardcover").percentage == 1
        assert not restarted.get_hardcover_details(book.id).has_pending_sync
        assert api.update_progress.call_args.kwargs["finished_at"] == restarted.get_book_by_id(book.id).finished_at
    finally:
        restarted.db_manager.close()


@pytest.mark.parametrize("automatic", [False, True])
def test_read_again_waits_for_the_previous_finish_to_reach_every_reader(shelf, automatic):
    from src.sync_clients.kosync_sync_client import KoSyncSyncClient

    db, book, api, container = shelf
    book.kosync_doc_id = "book-hash"
    db.save_book(book)
    db.save_state(State(book_id=book.id, client_name="manual", percentage=1, last_updated=1))
    api.get_latest_read.return_value = {"id": 31, "finished_at": "2025-01-10"}
    api.create_read_with_dates.return_value = 32
    reader = Mock()
    clients = {"KoSync": KoSyncSyncClient(reader, None), **container.sync_clients()}
    container.sync_clients = lambda: clients
    manager = SyncManager(database_service=db, sync_clients=clients)
    reread = manager.progress_reset_service.start_reread
    attempts = []

    def finish_on_reader(document_id, percentage, xpath):
        if percentage == 1:
            attempts.append(pool.submit(reread, book.id).result(timeout=5))
        return True

    reader.update_progress.side_effect = finish_on_reader
    with ThreadPoolExecutor(max_workers=1) as pool:
        if automatic:
            assert container.reading_date_service().auto_complete_finished_books(container)["completed"] == 1
        else:
            assert ReadingService(db).update_status(book.id, "completed", container)["success"]

    assert len(attempts) == 1 and not attempts[0]["success"]
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 31
    assert reread(book.id)["success"]
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 32
    assert db.get_state(book.id, "kosync").percentage == 0
    assert db.get_state(book.id, "hardcover") is None


def test_status_api_completes_the_read_with_its_dates(shelf, web):
    db, book, api, container = shelf
    db.update_book_reading_dates(book.id, started_at="2025-02-07", finished_at="2025-03-08")
    result = web.post(f"/api/reading/book/{book.id}/status", json={"status": "completed"})
    assert result.json["previous_status"] == "active"
    assert result.json["status"] == "completed"
    api.update_progress.assert_called_once()
    assert api.update_progress.call_args.args == (10, 320)
    assert api.update_progress.call_args.kwargs["finished_at"] == "2025-03-08"
    assert db.get_hardcover_details(book.id).hardcover_status_id == 3


def test_disabling_during_a_retry_keeps_the_latest_completion_before_delete(shelf):
    db, book, api, container = shelf
    reading = ReadingService(db)
    api.update_progress.return_value = None
    reading.set_progress(book.id, 0.45, container)
    api.is_configured.return_value = False
    result = reading.mark_complete_with_sync(book.id, container, perform_delete=True)
    assert result["delete_skipped"]
    assert result["hardcover_pending"]
    api.update_progress.assert_called_once()
    api.is_configured.return_value = True
    api.update_progress.return_value = {"success": True, "read_id": 31}
    SyncManager(database_service=db, sync_clients=container.sync_clients()).sync_cycle()
    assert api.update_progress.call_args.args == (10, 320)
    assert db.get_state(book.id, "hardcover").percentage == 1


def test_auto_completion_neither_uses_nor_invents_hardcover_progress(shelf):
    db, book, api, container = shelf
    db.save_state(State(book_id=book.id, client_name="hardcover", percentage=1))
    dates = container.reading_date_service()
    assert dates.auto_complete_finished_books(container)["completed"] == 0
    assert ReadingService.max_progress(db.get_states_for_book(book.id)) == 0
    db.save_state(State(book_id=book.id, client_name="hardcover", percentage=0.7))
    db.save_state(State(book_id=book.id, client_name="manual", percentage=0.99))
    api.update_progress.return_value = None
    assert dates.auto_complete_finished_books(container)["completed"] == 1
    assert db.get_state(book.id, "hardcover").percentage == 0.7


def test_resolving_audio_does_not_replace_a_manual_page_edition(shelf):
    db, book, api, container = shelf
    api.get_all_editions.return_value = {"ebook": {"id": 6, "pages": 400}, "audio": {"id": 7, "audio_seconds": 8000}}
    container.hardcover_service().resolve_editions(db.get_hardcover_details(book.id))
    saved = db.get_hardcover_details(book.id)
    assert (saved.hardcover_edition_id, saved.hardcover_pages) == ("5", 320)
    assert (saved.hardcover_audio_edition_id, saved.hardcover_audio_seconds) == ("7", 8000)


def test_edition_outage_retries_and_falls_back_to_physical_with_pages(shelf):
    db, book, api, container = shelf
    details = db.get_hardcover_details(book.id)
    details.hardcover_edition_id = details.hardcover_pages = None
    db.save_hardcover_details(details)
    api.get_all_editions.side_effect = [None, {"ebook": {"id": 1, "pages": 0}, "physical": {"id": 3, "pages": 240}}]
    ReadingService(db).set_progress(book.id, 0.5, container)
    assert db.get_hardcover_details(book.id).hardcover_pages is None
    api.update_progress.assert_not_called()
    SyncManager(database_service=db, sync_clients=container.sync_clients()).sync_cycle()
    assert api.update_progress.call_args.args == (10, 120)
    assert api.update_progress.call_args.kwargs["edition_id"] == "3"


def test_background_match_uses_local_metadata_but_declines_uncertain_hits(shelf):
    db, book, api, container = shelf
    book = db.save_book(Book(title=book.title, author=book.author, sync_mode="ebook_only", status="active"))
    service = container.hardcover_service()
    api.search_by_title_author.return_value = {"book_id": 22, "title": "The Lighthouse", "authors": ["B. Writer"]}
    service.automatch_hardcover(book)
    assert db.get_hardcover_details(book.id) is None
    api.search_by_title_author.return_value["authors"] = ["A. Writer"]
    api.find_user_book.return_value = {
        "id": 44, "status_id": 3, "user_book_reads": [
            {"id": 41, "started_at": "2025-01-01", "finished_at": "2025-01-10"},
        ],
    }
    service.automatch_hardcover(book)
    assert db.get_hardcover_details(book.id).hardcover_user_book_id == 44
    assert db.get_book_by_id(book.id).started_at is None
    assert db.get_book_by_id(book.id).finished_at is None
    api.update_status.assert_not_called()


def test_failed_adoption_retries_without_creating_a_duplicate_or_replaying_old_progress(shelf):
    db, book, api, container = shelf
    db.save_state(State(book_id=book.id, client_name="hardcover", percentage=1))
    db.save_state(State(book_id=book.id, client_name="manual", percentage=0.25))
    api.find_user_book.side_effect = [RuntimeError("Offline"), {"id": 12, "status_id": 2, "user_book_reads": []}]
    container.hardcover_service().link(book, {"book_id": 22, "edition_id": 6, "pages": 400}, mode="pages")
    assert db.get_state(book.id, "hardcover") is None
    assert db.get_hardcover_details(book.id).has_pending_sync
    api.update_status.assert_not_called()
    api.update_progress.assert_not_called()
    SyncManager(database_service=db, sync_clients=container.sync_clients()).sync_cycle()
    assert api.update_progress.call_args.args == (12, 100)
    api.update_status.assert_not_called()


@pytest.fixture
def web(shelf):
    from flask import Flask

    from src.api.hardcover_routes import hardcover_bp
    from src.blueprints.reading_bp import reading_bp

    db, book, api, container = shelf
    container.hardcover_client = lambda: api
    app = Flask(__name__)
    app.config.update(TESTING=True, database_service=db, container=container)
    app.register_blueprint(hardcover_bp)
    app.register_blueprint(reading_bp)
    manager = SyncManager(database_service=db, sync_clients=container.sync_clients())
    container.sync_manager = lambda: manager
    return app.test_client()


def test_resolve_uses_provider_id_and_asin_for_an_actual_audiobook(shelf, web):
    db, book, api, container = shelf
    book = db.save_book(Book(abs_id="shelf-9", title=book.title, author=book.author, sync_mode="audiobook"))
    provider = Mock()
    provider.get_item_details.return_value = {"media": {"metadata": {"asin": "B12345"}}}
    container.hardcover_service().abs_client = provider
    container.abs_client = lambda: provider
    api.search_by_asin.return_value = {"book_id": 24, "title": book.title}
    api.search_by_isbn.return_value = None
    api.search_by_title_author.return_value = None
    api.get_book_editions.return_value = [{"id": 11, "audio_seconds": 4000}]
    api.get_book_author.return_value = book.author
    response = web.get(f"/api/hardcover/resolve?abs_id={book.id}")
    provider.get_item_details.assert_called_once_with("shelf-9")
    api.search_by_asin.assert_called_once_with("B12345")
    assert response.json["book_id"] == 24


@pytest.mark.parametrize("reader_state", ["bookfusion", "bookfusion_local"])
def test_cover_change_and_offline_unlink_preserve_local_history_and_cancel_delivery(shelf, web, reader_state):
    db, book, api, container = shelf
    db.add_reading_journal(book.id, event="started")
    db.save_state(State(book_id=book.id, client_name=reader_state, percentage=0.4, last_updated=1))
    db.save_state(State(book_id=book.id, client_name="hardcover", percentage=0.1))
    api.update_progress.return_value = None
    ReadingService(db).set_progress(book.id, 0.6, container)
    cover = "https://images.example.org/cover.png"
    response = web.post(f"/api/book/{book.id}/cover", json={
        "source": "hardcover", "book_id": 999, "slug": "another-title", "cached_image": cover,
    })
    assert response.status_code == 200
    assert db.get_hardcover_details(book.id).hardcover_book_id == "21"
    api.is_configured.return_value = False
    assert web.delete(f"/link-hardcover/{book.id}").status_code == 200
    api.is_configured.return_value = True
    SyncManager(database_service=db, sync_clients=container.sync_clients()).sync_cycle()
    api.search_by_title_author.return_value = {"book_id": 21, "title": book.title, "authors": [book.author]}
    container.hardcover_service().automatch_hardcover(db.get_book_by_id(book.id))
    assert db.get_hardcover_details(book.id) is None
    assert db.get_state(book.id, "hardcover") is None
    assert db.get_state(book.id, "manual").percentage == 0.6
    assert db.get_state(book.id, reader_state).percentage == 0.4
    assert db.get_reading_journals(book.id)[0].event == "started"
    assert db.get_book_by_id(book.id).custom_cover_url == cover
    api.update_progress.assert_called_once()


def test_explicit_audio_and_status_only_links_override_default_ebook_format(shelf, web):
    db, book, api, container = shelf
    api.get_book_editions.return_value = [{"id": 18, "audio_seconds": 3600}]
    assert web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": 18}).status_code == 200
    ReadingService(db).set_progress(book.id, 0.5, container)
    assert api.update_progress.call_args.kwargs["audio_seconds"] == 3600
    assert api.update_progress.call_args.kwargs["edition_id"] == "18"
    assert web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": None}).status_code == 200
    ReadingService(db).set_progress(book.id, 0.6, container)
    api.update_progress.assert_called_once()
    assert not db.get_hardcover_details(book.id).has_pending_sync


def test_reread_requires_confirmation_to_detach_bookfusion_and_preserves_history(shelf, web):
    db, book, api, container = shelf
    book.ebook_filename = "lighthouse.epub"
    db.save_book(book)
    db.link_bookfusion_progress(book, "73", book.title, "a" * 64)
    db.save_state(State(book_id=book.id, client_name="bookfusion", percentage=1, last_updated=1))
    ReadingService(db).mark_complete_with_sync(book.id, container)
    api.get_latest_read.return_value = {"id": 31, "finished_at": "2025-01-10"}
    api.create_read_with_dates.return_value = 32

    url = f"/api/reading/book/{book.id}/reread"
    assert web.post(url).status_code == 409
    assert db.get_book_by_id(book.id).status == "completed"
    assert db.get_bookfusion_progress_link(book.id).user_book_id == "73"
    assert web.post(url, json={"unlink_bookfusion": True}).json["success"]
    assert db.get_bookfusion_progress_link(book.id) is None
    assert not db.get_states_for_book(book.id)
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 32
    assert any(entry.event == "finished" for entry in db.get_reading_journals(book.id))


def test_reread_after_a_lost_insert_response_reuses_the_new_session(shelf, web):
    db, book, api, container = shelf
    reading = ReadingService(db)
    db.update_book_reading_dates(book.id, started_at="2025-01-03", finished_at="2025-01-10")
    reading.mark_complete_with_sync(book.id, container)
    assert db.get_book_by_id(book.id).read_count == 1
    db.save_kosync_document(KosyncDocument("book-hash", "chapter-10", 1, linked_book_id=book.id))
    today = date.today().isoformat()
    api.get_latest_read.side_effect = [
        {"id": 31, "started_at": "2025-01-03", "finished_at": "2025-01-10"},
        {"id": 32, "started_at": today, "finished_at": None},
    ]
    api.create_read_with_dates.return_value = None
    result = web.post(f"/api/reading/book/{book.id}/reread")
    assert result.status_code == 200
    assert result.json["hardcover_pending"]
    assert not db.get_states_for_book(book.id)
    assert db.get_kosync_document("book-hash").percentage == 0
    assert db.get_kosync_document("book-hash").linked_book_id == book.id
    assert web.post(f"/api/reading/book/{book.id}/reread").status_code == 409
    container.sync_manager().sync_cycle()
    api.create_read_with_dates.assert_called_once()
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 32
    api.update_progress.return_value = {"success": True, "read_id": 32}
    reading.set_progress(book.id, 0.05, container)
    assert api.update_progress.call_args.args == (10, 16)
    assert api.update_progress.call_args.kwargs["started_at"] == today
    assert api.update_progress.call_args.kwargs["finished_at"] is None


def test_reread_keeps_previous_finishes_in_their_own_month_and_year(shelf, web):
    db, book, api, container = shelf
    container.hardcover_service().unlink(book.id)
    reading = ReadingService(db)
    db.update_book_reading_dates(book.id, started_at="2025-01-03", finished_at="2025-01-10")
    reading.mark_complete_with_sync(book.id, container)
    assert web.post(f"/api/reading/book/{book.id}/reread").status_code == 200
    stats = ReadingStatsService(db)
    assert stats.get_year_stats(2025)["books_finished"] == 1
    previous = next(j for j in db.get_reading_journals(book.id) if j.event == "finished")
    assert web.patch(f"/api/reading/journal/{previous.id}", json={"created_at": "2025-02-11"}).status_code == 200
    assert db.get_book_by_id(book.id).finished_at is None
    assert stats.get_year_stats(2025)["monthly_finished"][:2] == [0, 1]
    reading.mark_complete_with_sync(book.id, container)
    assert db.get_book_by_id(book.id).read_count == 2
    assert sorted(j.created_at.date().isoformat() for j in db.get_reading_journals(book.id)
                  if j.event == "finished") == ["2025-02-11", date.today().isoformat()]


@pytest.mark.parametrize("reset_confirmed,followup", [(False, [0.05]), (True, []), (False, [0, 1])])
def test_reader_still_at_100_after_a_reread_requires_a_confirmed_reset(shelf, monkeypatch, reset_confirmed, followup):
    from src.sync_clients.abs_ebook_sync_client import ABSEbookSyncClient

    monkeypatch.setenv("SYNC_ABS_EBOOK", "true")
    db, book, api, container = shelf
    book.ebook_item_id = "reader-id"
    db.save_book(book)
    ReadingService(db).mark_complete_with_sync(book.id, container)
    api.get_latest_read.return_value = {"id": 31, "finished_at": "2025-01-10"}
    api.create_read_with_dates.return_value = 32
    abs_api = Mock()
    abs_api.update_ebook_progress.return_value = reset_confirmed
    abs_api.get_progress.side_effect = [{"ebookProgress": pct} for pct in [1, *followup]]
    clients = {**container.sync_clients(), "ABSEbook": ABSEbookSyncClient(abs_api, None)}
    manager = SyncManager(database_service=db, sync_clients=clients)
    result = manager.progress_reset_service.start_reread(book.id)
    assert result.get("failed_clients", []) == ([] if reset_confirmed else ["ABSEbook"])
    api.update_progress.return_value = {"success": True, "read_id": 32}
    manager.sync_cycle(target_book_id=book.id)
    if not reset_confirmed:
        assert not db.get_states_for_book(book.id)
    for position in followup:
        if position == 0:
            container.sync_clients = lambda: clients
            ReadingService(db).set_progress(book.id, 0.25, container)
        manager.sync_cycle(target_book_id=book.id)
        if position == 0:
            assert ReadingService.max_progress(db.get_states_for_book(book.id)) == 0.25
    assert db.get_state(book.id, "hardcover").percentage == (followup[-1] if followup else 1)
    assert api.update_progress.call_args.kwargs["expected_read_id"] == 32


def test_unchanged_readers_cannot_undo_a_manual_correction_after_reread(shelf, monkeypatch):
    from src.sync_clients.abs_ebook_sync_client import ABSEbookSyncClient
    from src.sync_clients.kosync_sync_client import KoSyncSyncClient

    monkeypatch.setenv("SYNC_ABS_EBOOK", "true")
    db, book, api, container = shelf
    book.ebook_item_id = "reader-id"
    book.kosync_doc_id = "book-hash"
    db.save_book(book)
    reading = ReadingService(db)
    reading.mark_complete_with_sync(book.id, container)
    api.get_latest_read.return_value = {"id": 31, "finished_at": "2025-01-10"}
    api.create_read_with_dates.return_value = 32
    api.update_progress.return_value = {"success": True, "read_id": 32}

    abs_api = Mock()
    abs_api.update_ebook_progress.return_value = False
    abs_api.get_progress.return_value = {"ebookProgress": 0.10}
    ko_api = Mock()
    ko_api.update_progress.return_value = False
    ko_api.get_progress.side_effect = [(None, None), (0, None), (0, None), (0.05, None), (0.05, None)]
    clients = {
        **container.sync_clients(),
        "ABSEbook": ABSEbookSyncClient(abs_api, None),
        "KoSync": KoSyncSyncClient(ko_api, None),
    }
    container.sync_clients = lambda: clients
    manager = SyncManager(database_service=db, sync_clients=clients)
    assert manager.progress_reset_service.start_reread(book.id)["success"]
    manager.sync_cycle(target_book_id=book.id)
    assert db.get_state(book.id, "absebook").percentage == 0.10
    reading.set_progress(book.id, 0.25, container)

    for expected in (0.25, 0.25, 0.05, 0.05):
        manager.sync_cycle(target_book_id=book.id)
        assert db.get_state(book.id, "hardcover").percentage == expected
        assert ReadingService.max_progress(db.get_states_for_book(book.id)) == expected


def test_pending_completion_cannot_be_discarded_by_a_reread_or_progress_edit(shelf, web):
    db, book, api, container = shelf
    api.update_progress.return_value = None
    ReadingService(db).mark_complete_with_sync(book.id, container)
    assert web.post(f"/api/reading/book/{book.id}/reread").status_code == 409
    assert web.post(f"/api/reading/book/{book.id}/progress", json={"percentage": 0.3}).status_code == 400
    assert db.get_hardcover_details(book.id).pending_progress == 1
    assert db.get_book_by_id(book.id).status == "completed"


def test_clear_does_not_claim_a_remote_zero_when_the_read_is_protected(shelf):
    db, book, api, container = shelf
    ReadingService(db).mark_complete_with_sync(book.id, container)
    api.update_progress.return_value = {"success": False, "protected": True}
    manager = SyncManager(database_service=db, sync_clients=container.sync_clients())
    manager.clear_progress(book.id)
    assert db.get_state(book.id, "hardcover") is None
    assert not db.get_hardcover_details(book.id).has_pending_sync


def test_only_a_confirmed_date_push_can_clear_the_current_remote_read(shelf, web):
    db, book, api, container = shelf
    db.update_book_reading_dates(book.id, started_at="2025-01-03")
    ReadingService(db).set_progress(book.id, 0.3, container)
    read = {"id": 31, "started_at": "2025-01-03", "finished_at": None}
    api.find_user_book.return_value["user_book_reads"] = [read]
    url = f"/api/reading/book/{book.id}/dates"
    assert web.post(url, json={"started_at": None}).status_code == 200
    assert web.post(url + "/sync-hardcover").status_code == 400
    api.update_read_dates.assert_not_called()
    api.update_read_dates.return_value = True
    assert web.post(url + "/sync-hardcover", json={"clear_missing": True}).status_code == 200
    api.update_read_dates.assert_called_once_with(31, started_at=None, finished_at=None)
    read["id"] = 99
    assert web.post(url + "/sync-hardcover", json={"clear_missing": True}).status_code == 400
    assert web.post(url + "/pull-hardcover").status_code == 400
    api.update_read_dates.assert_called_once()
    assert db.get_book_by_id(book.id).started_at is None


def test_failed_account_check_cannot_queue_a_new_link_for_the_next_reader(shelf, web):
    db, book, api, container = shelf
    container.hardcover_service().unlink(book.id)
    ReadingService(db).set_progress(book.id, 0.25, container)
    api.get_user_id.return_value = None
    api.get_book_editions.return_value = [{"id": 19, "pages": 400}]

    result = web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": 19})
    api.get_user_id.return_value = 84
    container.sync_manager().sync_cycle()

    api.update_progress.assert_not_called()
    assert result.status_code == 409
    assert db.get_hardcover_details(book.id) is None


def test_enabling_after_startup_retries_only_on_the_original_account(shelf):
    db, book, api, container = shelf
    api.is_configured.return_value = False
    manager = SyncManager(database_service=db, sync_clients=container.sync_clients())
    api.is_configured.return_value = True
    api.update_progress.return_value = None
    ReadingService(db).set_progress(book.id, 0.5, container)
    api.get_user_id.return_value = 84
    api.update_progress.return_value = {"success": True, "read_id": 31}
    manager.sync_cycle()
    assert db.get_hardcover_details(book.id).pending_progress == 0.5
    api.update_progress.assert_called_once()
    api.get_user_id.return_value = 42
    manager.sync_cycle()
    assert db.get_state(book.id, "hardcover").percentage == 0.5


def test_manual_rollback_overrides_a_stale_finished_reader_until_it_moves(shelf):
    db, book, api, container = shelf
    db.save_state(State(book_id=book.id, client_name="kosync", percentage=1, last_updated=1))
    result = ReadingService(db).set_progress(book.id, 0.35, container)
    assert result["success"]
    dates = container.reading_date_service()
    assert dates.auto_complete_finished_books(container)["completed"] == 0
    assert ReadingService.max_progress(db.get_states_for_book(book.id)) == 0.35
    filters = dict(page=1, page_size=10, search="", sort="progress", direction="desc")
    assert db.get_dashboard_page(**filters, filter_name="currently_reading")[1] == 1
    assert db.get_dashboard_page(**filters, filter_name="finished")[1] == 0
    manual = db.get_state(book.id, "manual")
    db.save_state(State(book_id=book.id, client_name="kosync", percentage=0.45, last_updated=manual.last_updated + 1))
    db.save_state(State(book_id=book.id, client_name="hardcover", percentage=1, last_updated=manual.last_updated + 2))
    assert ReadingService.max_progress(db.get_states_for_book(book.id)) == 0.45
    assert db.get_dashboard_page(**filters, filter_name="finished")[1] == 0


def test_editing_an_edition_during_a_rejected_completion_keeps_the_retry(shelf, web):
    db, book, api, container = shelf
    api.update_progress.return_value = None
    ReadingService(db).mark_complete_with_sync(book.id, container)
    api.get_book_editions.return_value = [{"id": 19, "pages": 290}]
    result = web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": 19})
    assert result.json["hardcover_pending"]
    assert db.get_hardcover_details(book.id).pending_progress == 1
    api.update_progress.return_value = {"success": True, "read_id": 31}
    container.sync_manager().sync_cycle()
    assert api.update_progress.call_args.args == (10, 290)
    assert api.update_progress.call_args.kwargs["edition_id"] == "19"


def test_manual_tracking_skips_unmapped_services(shelf):
    from src.sync_clients.abs_sync_client import ABSSyncClient
    from src.sync_clients.storyteller_sync_client import StorytellerSyncClient

    db, book, api, container = shelf
    abs_api = Mock()
    storyteller_api = Mock()
    clients = container.sync_clients()
    clients["ABS"] = ABSSyncClient(abs_api, None, None)
    clients["Storyteller"] = StorytellerSyncClient(storyteller_api, None)
    container.sync_clients = lambda: clients
    result = ReadingService(db).set_progress(book.id, 0.15, container)
    assert result == {"success": True, "percentage": 0.15}
    api.update_progress.assert_called_once()
    assert db.get_state(book.id, "hardcover").percentage == 0.15


def test_protected_completion_keeps_the_mapping_until_the_read_is_resolved(shelf):
    db, book, api, container = shelf
    api.update_progress.return_value = {"success": False, "protected": True, "read_id": 99}
    result = ReadingService(db).mark_complete_with_sync(book.id, container, perform_delete=True)
    assert result["delete_skipped"] and result["hardcover_protected"]
    assert db.get_book_by_id(book.id).status == "completed"
    assert db.get_hardcover_details(book.id).read_conflict
    assert not db.get_hardcover_details(book.id).has_pending_sync
    api.update_progress.return_value = {"success": True, "read_id": 100}
    retried = ReadingService(db).mark_complete_with_sync(book.id, container)
    api.update_progress.assert_called_once()
    assert retried["hardcover_protected"]


def test_edition_edit_keeps_the_bound_read_when_hardcover_has_moved_on(shelf, web):
    db, book, api, container = shelf
    ReadingService(db).set_progress(book.id, 0.25, container)
    api.find_user_book.return_value["user_book_reads"] = [{"id": 99, "started_at": "2026-12-01", "finished_at": None}]
    api.get_book_editions.return_value = [{"id": 19, "pages": 400}]
    api.update_progress.return_value = {"success": False, "protected": True, "read_id": 99}
    result = web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": 19})
    assert api.update_progress.call_args.kwargs["expected_read_id"] == 31
    assert result.json["hardcover_protected"]
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 31


def test_status_only_reread_cannot_replace_the_previous_finish(shelf, web):
    db, book, api, container = shelf
    reading = ReadingService(db)
    reading.mark_complete_with_sync(book.id, container)
    web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": None})
    assert web.post(f"/api/reading/book/{book.id}/reread").status_code == 200
    reading.mark_complete_with_sync(book.id, container)
    api.find_user_book.return_value["user_book_reads"] = [
        {"id": 31, "started_at": "2025-01-03", "finished_at": "2025-01-10"},
    ]
    result = web.post(f"/api/reading/book/{book.id}/dates/sync-hardcover", json={"clear_missing": True})
    api.update_read_dates.assert_not_called()
    assert result.status_code == 400
    api.create_read_with_dates.assert_not_called()


def test_linking_during_a_local_reread_leaves_the_old_open_session_alone(shelf, web):
    db, book, api, container = shelf
    container.hardcover_service().unlink(book.id)
    reading = ReadingService(db)
    reading.mark_complete_with_sync(book.id, container)

    def editions_while_starting_reread(_book_id):
        assert container.sync_manager().progress_reset_service.start_reread(book.id)["success"]
        reading.set_progress(book.id, 0.05, container)
        return [{"id": 19, "pages": 400}]

    old_read = {"id": 31, "started_at": "2025-01-03", "finished_at": None}
    api.find_user_book.return_value["user_book_reads"] = [old_read]
    api.get_latest_read.return_value = old_read
    api.get_book_editions.side_effect = editions_while_starting_reread
    api.create_read_with_dates.return_value = 32
    api.update_progress.return_value = {"success": True, "read_id": 32}
    assert web.post(f"/link-hardcover/{book.id}", json={"book_id": 21, "edition_id": 19}).status_code == 200
    api.create_read_with_dates.assert_called_once()
    assert api.update_progress.call_args.kwargs["expected_read_id"] == 32
    assert db.get_hardcover_details(book.id).hardcover_user_book_read_id == 32


@pytest.mark.parametrize("duration,current_time", [(None, 360), (1800, 0)])
def test_audio_without_a_percentage_does_not_block_kosync_after_an_edit(shelf, duration, current_time):
    from src.sync_clients.abs_sync_client import ABSSyncClient
    from src.sync_clients.kosync_sync_client import KoSyncSyncClient

    db, _, api, container = shelf
    book = db.save_book(Book(
        title="Still processing", abs_id="audio-1", sync_mode="audiobook", kosync_doc_id="book-hash",
        status="active", duration=duration,
    ))
    db.save_hardcover_details(HardcoverDetails(
        book_id=book.id, hardcover_book_id="22", hardcover_audio_edition_id="6", hardcover_audio_seconds=1800,
        hardcover_user_book_id=11, hardcover_status_id=2,
    ))
    api.find_user_book.return_value["id"] = 11
    db.save_state(State(book_id=book.id, client_name="abs", timestamp=180, percentage=None, last_updated=1))
    ReadingService(db).set_progress(book.id, 0.25, container)
    assert db.get_state(book.id, "hardcover").percentage == 0.25
    audio = Mock()
    audio.get_progress.return_value = {"currentTime": current_time}
    ko = Mock()
    ko.get_progress.return_value = (0.40, None)
    clients = {**container.sync_clients(), "ABS": ABSSyncClient(audio, None, None), "KoSync": KoSyncSyncClient(ko, None)}
    SyncManager(database_service=db, sync_clients=clients).sync_cycle(target_book_id=book.id)

    assert db.get_state(book.id, "hardcover").percentage == 0.40
    assert api.update_progress.call_args.kwargs["current_percentage"] == 0.40


def test_offline_audiobook_does_not_confirm_a_failed_reread_reset(shelf):
    from src.sync_clients.abs_sync_client import ABSSyncClient

    db, _, _, _ = shelf
    book = db.save_book(Book(title="Audio reread", abs_id="audio-1", sync_mode="audiobook", status="completed", duration=1800))
    audio = Mock()
    audio.update_progress.return_value = {"success": False}
    audio.get_progress.side_effect = [None, {"currentTime": 1800}]
    manager = SyncManager(database_service=db, sync_clients={"ABS": ABSSyncClient(audio, None, None)})
    assert manager.progress_reset_service.start_reread(book.id)["failed_clients"] == ["ABS"]
    manager.sync_cycle(target_book_id=book.id)
    manager.sync_cycle(target_book_id=book.id)
    assert db.get_state(book.id, "abs") is None
