"""Exercise Hardcover's GraphQL boundary without writing to a real library."""

from unittest.mock import Mock

import pytest

from src.api.hardcover_client import HardcoverClient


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
