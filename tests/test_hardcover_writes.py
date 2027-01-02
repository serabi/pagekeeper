"""Exercise Hardcover's GraphQL boundary without writing to a real library."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.api.hardcover_client import HardcoverClient
from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails
from src.services.hardcover_service import HardcoverService
from src.services.reading_date_service import ReadingDateService
from src.services.reading_service import ReadingService
from src.sync_clients.hardcover_sync_client import HardcoverSyncClient


@pytest.fixture
def hardcover(monkeypatch):
    monkeypatch.setenv("HARDCOVER_TOKEN", "Bearer test-token")
    client = HardcoverClient()
    client._min_interval = 0
    client.post_json_with_retries = Mock()
    return client


def response(data, **extra):
    result = Mock(status_code=200)
    result.json.return_value = {"data": data, **extra}
    return result


def test_change_status_leaves_privacy_to_hardcover_and_rejects_partial_success(hardcover):
    data = {"insert_user_book": {"user_book": {"id": 10, "status_id": 2}}}
    hardcover.post_json_with_retries.return_value = response(data, errors=[{"message": "Rejected"}])

    assert hardcover.update_status(20, 2) is None
    sent = hardcover.post_json_with_retries.call_args.kwargs["json_body"]
    assert sent["variables"]["object"] == {"book_id": 20, "status_id": 2}


def test_unavailable_user_library_cannot_be_mistaken_for_missing_book(hardcover):
    hardcover.post_json_with_retries.side_effect = [
        response({"me": [{"id": 1}]}), response({"user_books": None}), response({"user_books": []}),
    ]
    with pytest.raises(RuntimeError):
        hardcover.find_user_book(20)
    assert hardcover.find_user_book(20) is None


def test_read_mutations_require_the_expected_read_back(hardcover):
    no_read = response({"update_user_book_read": {"error": None, "user_book_read": None}})
    hardcover.post_json_with_retries.side_effect = [
        no_read,
        response({"user_book_reads": [{"id": 31, "started_at": "2026-12-10", "finished_at": None}]}),
        no_read,
    ]
    assert not hardcover.update_read_dates(31, started_at="2026-12-10")
    assert not hardcover.update_progress(10, 60, current_percentage=0.3)


@pytest.mark.parametrize("percentage", [0, 0.05, 1])
def test_reset_or_ordinary_progress_never_rewrites_a_finished_read(hardcover, percentage):
    read = {"id": 31, "started_at": "2026-12-10", "finished_at": "2026-12-30"}
    hardcover.post_json_with_retries.return_value = response({"user_book_reads": [read]})
    hardcover.update_progress(10, int(200 * percentage), current_percentage=percentage, is_finished=percentage == 1)
    assert hardcover.post_json_with_retries.call_count == 1


def test_reset_without_a_read_does_not_create_an_empty_session(hardcover):
    hardcover.post_json_with_retries.return_value = response({"user_book_reads": []})
    hardcover.update_progress(10, 0)
    assert hardcover.post_json_with_retries.call_count == 1


def test_repeat_audio_progress_keeps_live_dates_and_reaches_full_duration(hardcover):
    read = {"id": 31, "started_at": "2026-12-10", "finished_at": None}
    hardcover.post_json_with_retries.side_effect = [
        response({"user_book_reads": [read]}),
        response({"update_user_book_read": {"user_book_read": {"id": 31}}}),
    ]
    result = hardcover.update_progress(
        10, 0, audio_seconds=8000, current_percentage=0.99, is_finished=True,
        started_at="2026-12-22", finished_at="2026-12-30",
    )
    assert result == {"success": True, "read_id": 31}
    variables = hardcover.post_json_with_retries.call_args.kwargs["json_body"]["variables"]
    assert variables == {
        "id": 31, "startedAt": "2026-12-10", "finishedAt": "2026-12-30",
        "pages": None, "seconds": 8000, "editionId": None,
    }


def test_lost_completion_response_is_confirmed_by_the_matching_finished_read(hardcover):
    read = {
        "id": 31, "started_at": "2026-12-10", "finished_at": "2026-12-30",
        "edition_id": 9, "progress_pages": 320,
    }
    hardcover.post_json_with_retries.return_value = response({"user_book_reads": [read]})
    result = hardcover.update_progress(
        10, 320, edition_id="9", current_percentage=1, is_finished=True,
        started_at="2026-12-10", finished_at="2026-12-30", expected_read_id=31,
    )
    assert result == {"success": True, "read_id": 31}
    assert hardcover.post_json_with_retries.call_count == 1


def test_edition_lookup_distinguishes_outage_from_no_editions(hardcover):
    hardcover.post_json_with_retries.side_effect = [
        response(None), response({"books_by_pk": {
            "default_audio_edition": None, "default_ebook_edition": None, "default_physical_edition": None,
        }}),
    ]
    assert hardcover.get_all_editions(20) is None
    assert hardcover.get_all_editions(20) == {}


def test_cannot_advance_a_different_open_read(hardcover):
    read = {"id": 34, "started_at": "2026-12-10", "finished_at": None}
    hardcover.post_json_with_retries.return_value = response({"user_book_reads": [read]})
    result = hardcover.update_progress(10, 70, current_percentage=0.35, expected_read_id=33)
    assert result["protected"]
    assert hardcover.post_json_with_retries.call_count == 1


@pytest.fixture
def linked_book(tmp_path, hardcover):
    db = DatabaseService(tmp_path / "linked.db")
    book = db.save_book(Book(title="Lost responses", sync_mode="ebook_only", status="active"))
    details = HardcoverDetails(
        book_id=book.id, hardcover_book_id="21", hardcover_edition_id="9", hardcover_pages=320,
        hardcover_user_book_id=10, hardcover_status_id=2,
    )
    details.hardcover_user_id = 1
    db.save_hardcover_details(details)
    yield HardcoverService(hardcover, db), book
    db.db_manager.close()


def test_historical_finish_keeps_an_unknown_start_local_and_on_hardcover(linked_book, hardcover):
    service, book = linked_book
    db = service.database_service
    db.update_book_reading_dates(book.id, finished_at="2024-02-06")
    container = SimpleNamespace(
        sync_clients=lambda: {"Hardcover": HardcoverSyncClient(service)},
        reading_date_service=lambda: ReadingDateService(db, hardcover, None),
    )
    http = hardcover.post_json_with_retries
    http.side_effect = [
        response({"me": [{"id": 1}]}),
        response({"user_book_reads": []}),
        response({"insert_user_book_read": {"user_book_read": {"id": 31}}}),
        response({"insert_user_book": {"user_book": {"id": 10, "status_id": 3}}}),
    ]

    result = ReadingService(db).mark_complete_with_sync(book.id, container)

    assert result["success"] and not result.get("hardcover_pending")
    assert db.get_book_by_id(book.id).started_at is None
    sent = http.call_args_list[2].kwargs["json_body"]["variables"]
    assert sent["startedAt"] is None
    assert sent["finishedAt"] == "2024-02-06"


@pytest.mark.parametrize("start", ["2024-02-01", None])
def test_explicit_date_sync_can_resolve_a_backdated_finish_only_on_the_same_open_read(linked_book, hardcover, start):
    service, book = linked_book
    db = service.database_service
    db.update_book_reading_dates(book.id, started_at=start, finished_at="2024-02-06")
    dates = ReadingDateService(db, hardcover, None)
    container = SimpleNamespace(
        sync_clients=lambda: {"Hardcover": HardcoverSyncClient(service)},
        reading_date_service=lambda: dates,
    )
    read = {"id": 31, "started_at": "2025-01-01", "finished_at": None}
    http = hardcover.post_json_with_retries
    http.side_effect = [response({"me": [{"id": 1}]}), response({"user_book_reads": [read]})]
    result = ReadingService(db).mark_complete_with_sync(book.id, container)
    assert result["hardcover_protected"]
    assert http.call_count == 2

    for unsafe in (dict(read, id=32), dict(read, finished_at="2025-02-01")):
        before = http.call_count
        http.side_effect = [response({"user_books": [{"id": 10, "user_book_reads": [unsafe]}]})]
        assert not dates.push_dates_to_hardcover(book.id, force=True, clear_missing=start is None)[0]
        assert db.get_hardcover_details(book.id).read_conflict
        assert http.call_count == before + 1

    http.side_effect = [
        response({"user_books": [{"id": 10, "user_book_reads": [read]}]}),
        response({"user_book_reads": [read]}),
        response({"update_user_book_read": {"user_book_read": {"id": 31}}}),
        response({"insert_user_book": {"user_book": {"id": 10, "status_id": 3}}}),
    ]
    success, message = dates.push_dates_to_hardcover(book.id, force=True, clear_missing=start is None)
    assert success, message
    sent = http.call_args_list[-2].kwargs["json_body"]["variables"]
    assert (sent["id"], sent["startedAt"], sent["finishedAt"], sent["pages"]) == (31, start, "2024-02-06", 320)
    details = db.get_hardcover_details(book.id)
    assert not details.read_conflict and not details.has_pending_sync
    assert details.hardcover_status_id == 3


def test_completion_cannot_finish_before_an_existing_hardcover_start(hardcover):
    read = {"id": 31, "started_at": "2025-01-01", "finished_at": None}
    hardcover.post_json_with_retries.return_value = response({"user_book_reads": [read]})

    result = hardcover.update_progress(10, 320, current_percentage=1, is_finished=True, finished_at="2024-02-06")

    assert result["protected"]
    assert hardcover.post_json_with_retries.call_count == 1


def test_completion_retry_uses_the_dates_actually_sent(linked_book, hardcover):
    service, book = linked_book
    book.started_at = "2026-01-02"
    read = {"id": 31, "started_at": "2026-01-01", "finished_at": None}
    http = hardcover.post_json_with_retries
    http.side_effect = [response({"me": [{"id": 1}]}), response({"user_book_reads": [read]}), TimeoutError()]
    service.push_progress(book, 1)
    sent = http.call_args.kwargs["json_body"]["variables"]
    with pytest.raises(ValueError, match="confirm"):
        service.link(book, {"book_id": 21, "edition_id": 11, "pages": 410}, mode="pages")
    read.update(finished_at=sent["finishedAt"], edition_id=9, progress_pages=320)
    http.side_effect = [
        response({"user_book_reads": [read]}),
        response({"insert_user_book": {"user_book": {"id": 10, "status_id": 3}}}),
    ]
    service.retry_pending(book.id)
    details = service.database_service.get_hardcover_details(book.id)
    assert details.hardcover_status_id == 3 and details.hardcover_user_book_read_id == 31
    assert not details.has_pending_sync
    assert http.call_count == 5


def test_token_change_during_account_lookup_cannot_redirect_a_write(linked_book, hardcover, monkeypatch):
    service, book = linked_book
    tokens = []

    def respond(url, *, headers, json_body, **kwargs):
        tokens.append(headers["Authorization"])
        if "me {" in json_body["query"]:
            monkeypatch.setenv("HARDCOVER_TOKEN", "new-account")
            hardcover.reload_from_env()
            return response({"me": [{"id": len(tokens)}]})
        return response({"insert_user_book": {"user_book": {"id": 10, "status_id": 4}}})

    hardcover.post_json_with_retries.side_effect = respond
    assert service.push_local_status(book, "paused")
    assert tokens == ["Bearer test-token", "Bearer test-token"]
    assert not service.push_local_status(book, "active")
    assert tokens[2:] == ["Bearer new-account"]
