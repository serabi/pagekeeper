"""Synthetic integration regressions for the codebase review."""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.api.kosync_server import kosync_sync_bp
from src.blueprints import api, logs, tbr_bp
from src.db.database_service import DatabaseMigrator, DatabaseService
from src.db.models import Book, BookAlignment, GrimmoryBook, HardcoverDetails, State
from src.services.migration_service import MigrationService
from src.services.progress_reset_service import ProgressResetService
from src.services.reading_date_service import ReadingDateService
from src.services.status_machine import StatusMachine
from src.services.suggestion_service import _MIN_CANDIDATE_SCORE, SuggestionService
from src.sync_clients.libby_sync_client import LibbySyncClient
from src.sync_clients.sync_client_interface import SyncResult
from src.sync_manager import SyncManager


@pytest.fixture
def db(tmp_path):
    database = DatabaseService(tmp_path / "synthetic.db")
    yield database
    database.db_manager.close()


def test_log_records_are_redacted_before_handlers_and_on_historical_read(monkeypatch, tmp_path):
    fixture_secret = "synthetic fixture secret"
    monkeypatch.setenv("ABS_KEY", fixture_secret)
    records = []

    class Collector(logging.Handler):
        def emit(self, record):
            records.append((record.getMessage(), record.exc_text))

    fake_logger = logging.getLogger("pagekeeper.regression.redaction")
    collector = Collector()
    fake_logger.addHandler(collector)
    try:
        raise ValueError("synthetic exception with " + fixture_secret)
    except ValueError:
        fake_logger.exception("Fixture endpoint https://reader.invalid/?api_key=%s", "temporary-fixture-value")
    finally:
        fake_logger.removeHandler(collector)

    [(message, exception_text)] = records
    assert "api_key=***" in message
    assert "temporary-fixture-value" not in message
    assert fixture_secret not in exception_text

    history = tmp_path / "synthetic.log"
    history.write_text("Historical fixture: https://reader.invalid/?token=historical-fixture-value\n")
    monkeypatch.setattr(logs, "LOG_PATH", history)
    app = Flask(__name__)
    app.secret_key = "synthetic-session-key"
    app.register_blueprint(logs.logs_bp)
    response = app.test_client().get("/api/logs")
    assert response.status_code == 200
    assert "historical-fixture-value" not in response.get_data(as_text=True)
    assert "token=***" in response.get_data(as_text=True)


def test_loopback_requests_use_the_kosync_rate_limiter():
    app = Flask(__name__)
    app.register_blueprint(kosync_sync_bp)
    limiter = Mock()
    limiter.check.return_value = False
    app.config["rate_limiter"] = limiter
    web = app.test_client()

    assert web.get("/users/auth").status_code == 429
    assert web.get("/syncs/progress/synthetic-document").status_code == 429
    assert [call.args[0] for call in limiter.check.call_args_list] == ["127.0.0.1"] * 2


def test_db_managed_marker_avoids_loading_alignment_during_sync(db):
    book = db.save_book(Book(abs_id="managed-alignment", title="Existing alignment", transcript_file="DB_MANAGED"))
    manager = SyncManager.__new__(SyncManager)
    manager.database_service = db
    manager.alignment_service = Mock()
    manager.sync_clients = {}

    manager._sync_single_book(book, {})

    manager.alignment_service._get_alignment.assert_not_called()


def test_deferred_clear_wins_over_in_flight_sync_write(db, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "false")
    book = db.save_book(Book(abs_id="audio-clear", title="Clear test", started_at="2026-01-01"))
    remote = Mock()
    remote.update_progress.return_value = SyncResult(0, True)
    sync_lock = Lock()
    service = ProgressResetService(db, None, {"ABS": remote}, sync_lock, set(), Lock())
    sync_started, finish_write = Event(), Event()

    def write_in_flight_progress():
        sync_lock.acquire()
        try:
            sync_started.set()
            assert finish_write.wait(5)
            db.save_state(State(book_id=book.id, abs_id=book.abs_id, client_name="abs", percentage=0.89))
        finally:
            service.finish_sync_cycle()

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(write_in_flight_progress)
        try:
            assert sync_started.wait(5)
            assert service.clear_progress(book.abs_id)["deferred"] is True
        finally:
            finish_write.set()
        worker.result(timeout=5)
    assert db.get_book_by_id(book.id).started_at is None
    assert db.get_states_for_book(book.id)[0].percentage == 0
    assert remote.update_progress.call_args.args[1].locator_result.percentage == 0
    assert not sync_lock.locked()


def test_audio_without_text_syncs_percentage_but_not_positions(db):
    book = db.save_book(Book(abs_id="audio-only", title="No ebook"))
    abs_client = Mock()
    abs_client.get_text_from_current_state.return_value = None
    hardcover = Mock(accepts_unaligned_progress=True)
    hardcover.update_progress.return_value = SyncResult(0.48, True)
    kosync = Mock(accepts_unaligned_progress=False)

    manager = SyncManager.__new__(SyncManager)
    manager.database_service = db
    manager.ebook_parser = Mock()
    manager.sync_clients = {"ABS": abs_client, "Hardcover": hardcover, "KoSync": kosync}
    manager._determine_leader = Mock(return_value=("ABS", 0.48))
    states = {
        "ABS": SimpleNamespace(current={"pct": 0.48, "ts": 480}, previous_pct=0.1),
        "Hardcover": SimpleNamespace(current={}, previous_pct=0.1),
        "KoSync": SimpleNamespace(current={}, previous_pct=0.1),
    }
    manager._execute_sync_update(book, states, book.abs_id, book.title, manager.sync_clients)

    assert hardcover.update_progress.call_args.args[1].locator_result.percentage == 0.48
    kosync.update_progress.assert_not_called()
    assert {state.client_name: state.percentage for state in db.get_states_for_book(book.id)} == {
        "abs": 0.48, "hardcover": 0.48,
    }


def _libby_hardcover_manager(db):
    libby_api = Mock()
    libby_api.is_configured.return_value = True
    hardcover = Mock(accepts_unaligned_progress=True)
    hardcover.get_supported_sync_types.return_value = {"audiobook", "ebook"}
    hardcover.get_service_state.return_value = None
    hardcover.update_progress.side_effect = lambda _, request: SyncResult(request.locator_result.percentage, True)
    manager = SyncManager.__new__(SyncManager)
    manager.database_service = db
    manager.alignment_service = None
    manager.ebook_parser = Mock()
    manager.sync_delta_between_clients = 0.01
    manager.sync_clients = {"Libby": LibbySyncClient(libby_api, Mock()), "Hardcover": hardcover}
    return manager, hardcover


def test_small_libby_advances_add_up_to_a_sync(db):
    book = db.save_book(Book(abs_id="libby-small", title="Small", libby_psn_key="card-title", status="active"))
    db.save_state(State(book_id=book.id, abs_id=book.abs_id, client_name="hardcover", percentage=0.4))
    manager, hardcover = _libby_hardcover_manager(db)

    for pct in (0.4, 0.406, 0.412):
        manager._sync_single_book(book, {"Libby": {"card-title": {"pct": pct}}})

    assert hardcover.update_progress.call_args.args[1].locator_result.percentage == 0.412


def test_stale_libby_position_never_lowers_other_services(db):
    book = db.save_book(Book(abs_id="libby-stale", title="Stale", libby_psn_key="card-title", status="active"))
    db.save_state(State(book_id=book.id, abs_id=book.abs_id, client_name="hardcover", percentage=0.3))
    manager, hardcover = _libby_hardcover_manager(db)

    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.42}}})

    hardcover.update_progress.assert_not_called()
    assert {state.client_name: state.percentage for state in db.get_states_for_book(book.id)} == {
        "hardcover": 0.3, "libby": 0.42,
    }

    db.save_state(State(book_id=book.id, abs_id=book.abs_id, client_name="hardcover", percentage=0.9))
    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.45}}})

    hardcover.update_progress.assert_not_called()
    assert {state.client_name: state.percentage for state in db.get_states_for_book(book.id)} == {
        "hardcover": 0.9, "libby": 0.45,
    }



def test_clear_progress_is_not_undone_by_the_same_libby_sample(db, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "false")
    book = db.save_book(Book(abs_id="libby-clear", title="Clear", libby_psn_key="card-title", status="active"))
    manager, _ = _libby_hardcover_manager(db)
    manager._pending_clears, manager._pending_clears_lock = set(), Lock()
    manager.container = None
    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.42}}})
    ProgressResetService(db, None, manager.sync_clients, Lock(), set(), Lock()).clear_progress(book.id)

    assert manager._promote_libby_loans({"card-title": {"pct": 0.42}}) == []
    assert db.get_book_by_id(book.id).status == "not_started"
    assert [promoted.id for promoted in manager._promote_libby_loans({"card-title": {"pct": 0.45}})] == [book.id]


def test_clear_progress_zeroes_libby_and_keeps_its_cached_sample_as_marker(db, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "false")
    book = db.save_book(Book(abs_id="libby-cached", title="Cached", libby_psn_key="card-title", status="active"))
    manager, _ = _libby_hardcover_manager(db)
    manager._pending_clears, manager._pending_clears_lock = set(), Lock()
    manager.container = None
    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.42}}})
    manager.sync_clients["Libby"]._positions = {"card-title": {"pct": 0.45}}
    ProgressResetService(db, None, manager.sync_clients, Lock(), set(), Lock()).clear_progress(book.id)

    assert db.get_state(book.id, "libby").percentage == 0.0
    assert manager._promote_libby_loans({"card-title": {"pct": 0.45}}) == []


def test_clear_progress_marker_uses_cached_libby_sample_during_cooldown(db, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "false")
    book = db.save_book(Book(abs_id="libby-cooldown", title="Cooldown", libby_psn_key="card-title", status="active"))
    manager, _ = _libby_hardcover_manager(db)
    manager._pending_clears, manager._pending_clears_lock = set(), Lock()
    manager.container = None
    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.42}}})
    libby = manager.sync_clients["Libby"]
    libby._positions = {"card-title": {"pct": 0.45}}
    libby._disabled_until = time.time() + 60
    ProgressResetService(db, None, manager.sync_clients, Lock(), set(), Lock()).clear_progress(book.id)
    libby._disabled_until = 0

    assert manager._promote_libby_loans(libby._positions) == []


def test_first_sync_after_libby_promotion_starts_from_the_cleared_position(db, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "false")
    book = db.save_book(Book(abs_id="libby-restart", title="Restart", libby_psn_key="card-title", status="active"))
    manager, hardcover = _libby_hardcover_manager(db)
    manager._pending_clears, manager._pending_clears_lock = set(), Lock()
    manager.container = None
    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.45}}})
    ProgressResetService(db, None, manager.sync_clients, Lock(), set(), Lock()).clear_progress(book.id)
    hardcover.update_progress.reset_mock()

    positions = {"card-title": {"pct": 0.453}}
    [promoted] = manager._promote_libby_loans(positions)
    manager._sync_single_book(promoted, {"Libby": positions})

    assert hardcover.update_progress.call_args.args[1].locator_result.percentage == 0.453


def test_libby_led_sync_never_finishes_a_book(db):
    book = db.save_book(Book(abs_id="libby-end", title="End", libby_psn_key="card-title", status="active"))
    db.save_state(State(book_id=book.id, abs_id=book.abs_id, client_name="libby", percentage=0.9))
    libby_api = Mock()
    libby_api.is_configured.return_value = True
    hardcover = Mock(accepts_unaligned_progress=True)
    hardcover.get_supported_sync_types.return_value = {"audiobook", "ebook"}
    hardcover.get_service_state.return_value = None
    hardcover.update_progress.side_effect = lambda _, request: SyncResult(request.locator_result.percentage, True)
    manager = SyncManager.__new__(SyncManager)
    manager.database_service = db
    manager.alignment_service = None
    manager.ebook_parser = Mock()
    manager.sync_delta_between_clients = 0.01
    manager.sync_clients = {"Libby": LibbySyncClient(libby_api, Mock()), "Hardcover": hardcover}

    manager._sync_single_book(book, {"Libby": {"card-title": {"pct": 0.996}}})

    assert 0.9 < hardcover.update_progress.call_args.args[1].locator_result.percentage < 0.99
    assert ReadingDateService(db, None, None)._is_finished_by_state(book.id) is False


def test_legacy_import_resumes_without_overwriting_live_book(db, tmp_path):
    saved = db.save_book(Book(abs_id="already-imported", title="Renamed after import"))
    db.save_state(State(book_id=saved.id, abs_id=saved.abs_id, client_name="abs", percentage=0.8))
    mappings_path, states_path = tmp_path / "mappings.json", tmp_path / "states.json"
    mappings_path.write_text(json.dumps({"mappings": [
        {"abs_id": saved.abs_id, "title": "Original title", "hardcover_book_id": "17"},
        {"abs_id": "missing-from-db", "title": "Recovered"},
    ]}))
    states_path.write_text(json.dumps({saved.abs_id: {"abs_pct": 0.2}, "missing-from-db": {"abs_pct": 0.6}}))

    DatabaseMigrator(db, mappings_path, states_path).migrate()

    assert db.get_book_by_id(saved.id).title == "Renamed after import"
    assert db.get_states_for_book(saved.id)[0].percentage == 0.8
    assert db.get_hardcover_details(saved.id).hardcover_book_id == "17"
    recovered = db.get_book_by_abs_id("missing-from-db")
    assert db.get_states_for_book(recovered.id)[0].percentage == 0.6
    assert all(not path.exists() and path.with_suffix(".json.migrated").exists() for path in (mappings_path, states_path))


def test_alignment_migration_keeps_valid_rows_when_one_file_is_invalid(db, tmp_path):
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    valid = db.save_book(Book(abs_id="valid", title="Valid"))
    db.save_book(Book(abs_id="broken", title="Broken"))
    (transcripts / "valid_alignment.json").write_text('{"segments": []}')
    (transcripts / "deleted_alignment.json").write_text('{"segments": []}')
    (transcripts / "broken_alignment.json").write_text("broken JSON")

    MigrationService(db, None, tmp_path).migrate_legacy_data()

    with db.get_session() as session:
        alignment = session.query(BookAlignment).one()
        assert alignment.book_id == valid.id
        assert json.loads(alignment.alignment_map_json) == {"segments": []}


def test_invalid_legacy_start_date_allows_reading_transition(db):
    book = db.save_book(Book(abs_id="legacy-date", status="not_started", started_at="unknown"))

    result = StatusMachine(db).transition(book, "active", "local")

    assert result["success"]
    assert db.get_book_by_id(book.id).status == "active"
    event, = db.get_reading_journal_entries_for_book(book.id, event="started")
    assert isinstance(event.created_at, datetime)


def test_hardcover_correction_updates_current_timeline_only(db):
    book = db.save_book(Book(abs_id="date-correction", title="Second reading", started_at="2026-02-01"))
    old = db.add_reading_journal(book.id, "started", created_at=datetime(2025, 1, 1))
    recent = db.add_reading_journal(book.id, "started", created_at=datetime(2026, 2, 1))
    db.save_hardcover_details(HardcoverDetails(book_id=book.id, hardcover_book_id="17"))
    client = Mock()
    client.find_user_book.return_value = {"user_book_reads": [{"started_at": "2026-01-28T09:30:00Z"}]}

    success, _, _ = ReadingDateService(db, client, None).pull_dates_from_hardcover(book.id)

    assert success
    assert db.get_book_by_id(book.id).started_at == "2026-01-28"
    assert db.get_reading_journal(recent.id).created_at.date().isoformat() == "2026-01-28"
    assert db.get_reading_journal(old.id).created_at.date().isoformat() == "2025-01-01"


def test_tbr_remote_failure_is_retryable_and_ebook_start_sets_date(db, monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(tbr_bp.tbr_bp)
    hardcover = Mock()
    grimmory = Mock()
    grimmory.is_configured.return_value = False
    monkeypatch.setattr(tbr_bp, "get_database_service", lambda: db)
    monkeypatch.setattr(tbr_bp, "get_container", lambda: SimpleNamespace(
        hardcover_client=lambda: hardcover, grimmory_client=lambda: grimmory,
    ))
    web = app.test_client()
    remove, _ = db.add_tbr_item("Remote retry", hardcover_book_id="42")
    url = f"/api/reading/tbr/{remove.id}?remove_from_hc=true"
    hardcover.update_status.side_effect = [None, {"status_id": 6}]
    assert web.delete(url).status_code == 502
    assert db.get_tbr_item(remove.id) is not None
    assert web.delete(url).status_code == 200
    assert db.get_tbr_item(remove.id) is None

    book = db.save_book(Book(title="Start ebook", status="not_started", sync_mode="ebook_only"))
    item, _ = db.add_tbr_item(book.title, book_id=book.id)
    assert web.post(f"/api/reading/tbr/{item.id}/start").status_code == 200
    started = db.get_book_by_id(book.id)
    event = db.get_reading_journal_entries_for_book(book.id, "started")[0]
    assert started.status == "active"
    assert started.started_at == event.created_at.date().isoformat()
    assert db.get_tbr_item(item.id) is None


def test_dashboard_pages_and_refreshes_specific_library_ids(db, monkeypatch):
    with db.get_session() as session:
        session.add_all(Book(abs_id=f"synthetic-{i:02}", title=f"Édition {i:02}") for i in range(40))
    page_filters = dict(page_size=36, search="édition", filter_name="all", sort="title", direction="asc")
    first, total, _ = db.get_dashboard_page(page=1, **page_filters)
    second, _, _ = db.get_dashboard_page(page=2, **page_filters)
    assert (total, len(first), len(second)) == (40, 36, 4)
    assert {book.id for book in first}.isdisjoint(book.id for book in second)
    db.save_state(State(book_id=second[0].id, abs_id=second[0].abs_id, client_name="abs", percentage=0.42))
    app = Flask(__name__)
    app.register_blueprint(api.api_bp)
    monkeypatch.setattr(api, "get_database_service", lambda: db)
    response = app.test_client().get(f"/api/status?ids={second[0].id}")
    assert [(row["id"], row["unified_progress"]) for row in response.json["mappings"]] == [(second[0].id, 42)]


def test_scoped_grimmory_filename_query_keeps_unicode_ambiguity(db):
    for server, filename in (("default", "L’ÉTÉ.epub"), ("secondary", "l’été.epub"), ("default", "Other.epub")):
        db.save_grimmory_book(GrimmoryBook(server_id=server, filename=filename))
    assert {book.server_id for book in db.get_grimmory_books_for_filenames(["l’été.epub"])} == {"default", "secondary"}


@pytest.mark.parametrize("title,author", [
    ("L’Été des vagues 2", "Éva Moreno"),
    ("Lanterns of the North", "Rae North"),
    ("The Last Island: Volume 3", "A. Doe"),
    ("A Bridge of Light", ""),
])
def test_fuzzy_prefilter_preserves_scores_and_evidence(title, author):
    service = SuggestionService.__new__(SuggestionService)
    candidates = [
        (title, author), (f"{title}: A story", ""), ("L ete des vagues 3", "Eva Moreno"),
        ("Lights of the Northern Lantern", "Rae North"), ("An Island: Volume 2", "A Doe"),
        ("Bridge lights after dusk", "N. Tide"), ("Completely unrelated", "Unknown"), ("", ""),
    ]

    def normalize(pair):
        return service._normalize_title(pair[0]), service._normalize_author(pair[1])

    source = normalize((title, author))
    baseline, filtered = [], []
    for candidate in candidates:
        for priority in (0, 0.05, 0.1, 0.2):
            score, evidence = service._compute_match_score(title, author, *candidate)
            if score + priority >= _MIN_CANDIDATE_SCORE:
                baseline.append((candidate, priority, score, evidence))
                if service._can_reach_candidate_cutoff(*source, *normalize(candidate), priority):
                    filtered.append((candidate, priority, score, evidence))
    assert filtered == baseline


def test_hardcover_want_to_read_distinguishes_unavailable_and_empty_shelf(db, monkeypatch):
    from src.api.hardcover_client import HardcoverClient

    app = Flask(__name__)
    app.register_blueprint(tbr_bp.tbr_bp)
    hardcover = HardcoverClient()
    monkeypatch.setattr(hardcover, "is_configured", lambda: True)
    monkeypatch.setattr(hardcover, "query", Mock(side_effect=[None, {"me": [{"user_books": []}]}]))
    monkeypatch.setattr(tbr_bp, "get_database_service", lambda: db)
    monkeypatch.setattr(tbr_bp, "get_container", lambda: SimpleNamespace(hardcover_client=lambda: hardcover))
    web = app.test_client()
    url = "/api/reading/tbr/import-hardcover"

    assert web.post(url).status_code == 502
    empty = web.post(url)
    assert empty.status_code == 200
    assert empty.json == {"success": True, "imported": 0, "skipped": 0, "filtered": 0}


def test_hardcover_progress_does_not_start_a_new_read_when_lookup_fails(monkeypatch):
    from src.api.hardcover_client import HardcoverClient

    hardcover = HardcoverClient()
    query = Mock(return_value=None)
    monkeypatch.setattr(hardcover, "query", query)

    assert hardcover.update_progress(7, 42, current_percentage=0.42) is None
    assert query.call_count == 1
