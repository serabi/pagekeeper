import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup
from test_transcriber_cache_logic import audio_pipeline

from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails, State
from src.services.alignment_service import AlignmentService
from src.services.background_job_service import BackgroundJobService
from src.sync_clients.sync_client_interface import SyncResult
from src.sync_manager import SyncManager
from src.utils.settings_crypto import reset_settings_crypto


@pytest.fixture
def db(tmp_path):
    database = DatabaseService(str(tmp_path / "reader.db"))
    yield database
    database.db_manager.close()


@pytest.mark.parametrize("headers", [
    {"Origin": "http://other.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
def test_reader_post_rejects_cross_site_request(flask_app, headers):
    web = flask_app.test_client()
    with web.session_transaction() as session:
        session["is_admin"] = True

    assert web.post("/api/cancel-transcription/1", headers=headers).status_code == 403


def configure_worker(flask_app, db, tmp_path, make_transcriber, audio):
    transcriber = make_transcriber()
    ebook = tmp_path / "fixture.epub"
    ebook.touch()
    abs_client = Mock()
    abs_client.get_audio_files.return_value = audio
    parser = Mock()
    parser.extract_text_and_map.return_value = ("First middle audio part. Last audio part.", {})
    alignment = AlignmentService(db, Mock())
    alignment.polisher.rebuild_fragmented_sentences.side_effect = lambda segments, text: segments
    worker = BackgroundJobService(
        db, abs_client, Mock(), parser, transcriber, alignment, Mock(), None, None, tmp_path, tmp_path, tmp_path,
    )
    worker._phase_acquire_epub = Mock(return_value=(ebook, None))
    flask_app.config["database_service"] = db
    flask_app.config["sync_manager"].background_job_service = worker
    flask_app.config["sync_manager"].epub_cache_dir = tmp_path
    return worker, alignment


def finish(worker):
    worker._job_thread.join(timeout=10)
    assert not worker._job_thread.is_alive()


def test_whisper_retry_resumes_then_retries_alignment_without_audio(flask_app, db, tmp_path, audio_pipeline):
    make_transcriber, audio, provider, downloads = audio_pipeline
    book = db.save_book(Book(abs_id="fixture-audio", title="Fixture Book", status="pending", ebook_filename="fixture.epub"))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    web = flask_app.test_client()
    segment = {"start": 0.25, "end": 1, "text": "First audio part"}
    provider.transcribe.side_effect = [[segment], TimeoutError()]
    worker.check_pending_jobs()
    finish(worker)
    job = db.get_latest_job(book.id)
    assert "Retry from part 2 of 3" in job.last_error
    assert job.progress is None or job.progress < 1
    status = web.get("/api/processing-status").get_json()[str(book.id)]
    assert status["status"] == "failed_retry_later"

    # Reconstruct the worker and exercise a real retry post. An alignment-only failure must keep all chunks.
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    map_points = [{"char": 0, "ts": 0.25}, {"char": 30, "ts": 8.25}]
    alignment._generate_alignment_map = Mock(side_effect=[None, map_points])
    provider.transcribe.side_effect = [[segment], [], [segment]]
    assert web.post(f"/api/retry-transcription/{book.id}").get_json()["success"]
    worker.check_pending_jobs()
    finish(worker)
    assert db.get_book_by_id(book.id).status == "failed_retry_later"
    assert downloads == ["one", "two", "three"]
    assert worker.transcriber._job_cache(f"book-{book.id}").exists()
    db.set_setting("dashboard_date_sync_last_run", str(time.time()))
    flask_app.config["abs_service"] = Mock(is_available=Mock(return_value=False), get_audiobooks=Mock(return_value=[]))
    dashboard = BeautifulSoup(web.get("/").data, "html.parser")
    retry = dashboard.select_one(f'.book-card[data-book-id="{book.id}"] button[onclick^=retryTranscription]')
    assert retry.get_text(strip=True) == "Retry Processing"

    provider.reset_mock()
    worker.abs_client.get_audio_files.return_value = []
    assert web.post(f"/api/retry-transcription/{book.id}").get_json()["success"]
    worker.check_pending_jobs()
    finish(worker)
    provider.transcribe.assert_not_called()
    assert alignment._get_alignment(book.id) == map_points
    assert db.get_book_by_id(book.id).status == "active"
    assert not worker.transcriber._job_cache(f"book-{book.id}").exists()


@pytest.mark.parametrize("delete", [False, True])
def test_whisper_cancel_and_delete_block_late_results(flask_app, db, tmp_path, audio_pipeline, delete):
    make_transcriber, audio, provider, _ = audio_pipeline
    book = db.save_book(Book(abs_id="fixture-audio", title="Fixture Book", status="pending", ebook_filename="fixture.epub"))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    entered, release = threading.Event(), threading.Event()

    def blocking(_):
        entered.set()
        assert release.wait(10)
        return [{"start": 0.25, "end": 1, "text": "Late result"}]

    provider.transcribe.side_effect = blocking
    worker.check_pending_jobs()
    try:
        assert entered.wait(10)
        web = flask_app.test_client()
        status = web.get("/api/processing-status").get_json()[str(book.id)]
        assert status["job_phase"] == "Transcribing part 1 of 3" and status["job_progress"] is None
        if delete:
            assert web.post(f"/delete/{book.id}").status_code == 302
        else:
            assert web.post(f"/api/cancel-transcription/{book.id}").get_json()["success"]
            assert web.post(f"/api/retry-transcription/{book.id}").status_code == 409
    finally:
        release.set()
        finish(worker)
    current = db.get_book_by_id(book.id)
    if delete:
        assert current is None
        assert db.get_latest_job(book.id) is None
    else:
        assert current.status == "transcription_cancelled"
    assert not alignment.has_alignment(book.id)
    assert not worker.transcriber._job_cache(f"book-{book.id}").exists()


def test_whisper_realign_waits_for_guarded_publish(flask_app, db, tmp_path, audio_pipeline):
    make_transcriber, audio, provider, _ = audio_pipeline
    provider.transcribe.return_value = [{"start": 0.25, "end": 1, "text": "First middle audio part"}]
    book = db.save_book(Book(abs_id="fixture-audio", title="Fixture Book", status="pending", ebook_filename="fixture.epub"))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    alignment._generate_alignment_map = Mock(return_value=[{"char": 0, "ts": 0.25}, {"char": 30, "ts": 8.25}])
    flask_app.config["container"].alignment_service = lambda: alignment
    entered, release = threading.Event(), threading.Event()
    save = alignment._save_alignment

    def paused_save(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        save(*args, **kwargs)

    alignment._save_alignment = paused_save
    worker.check_pending_jobs()
    assert entered.wait(10)
    request = threading.Thread(target=flask_app.test_client().post, args=(f"/api/realign/{book.id}",))
    request.start()
    request.join(0.5)
    release.set()
    request.join(10)
    finish(worker)

    assert not alignment.has_alignment(book.id)
    assert db.get_book_by_id(book.id).status == "pending"


def test_whisper_retry_cannot_slip_into_realign(flask_app, db, tmp_path, audio_pipeline):
    make_transcriber, audio, _, _ = audio_pipeline
    book = db.save_book(Book(abs_id="fixture-audio", title="Fixture Book", status="failed_retry_later",
                             ebook_filename="fixture.epub"))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    flask_app.config["container"].alignment_service = lambda: alignment
    stopped, release = threading.Event(), threading.Event()
    realign = alignment.realign_book

    def paused_realign(book_id):
        stopped.set()
        assert release.wait(10)
        realign(book_id)

    alignment.realign_book = paused_realign
    realign_request = threading.Thread(target=flask_app.test_client().post, args=(f"/api/realign/{book.id}",))
    realign_request.start()
    assert stopped.wait(10)
    responses = []
    retry_request = threading.Thread(
        target=lambda: responses.append(flask_app.test_client().post(f"/api/retry-transcription/{book.id}"))
    )
    retry_request.start()
    retry_request.join(0.5)
    release.set()
    realign_request.join(10)
    retry_request.join(10)

    assert responses[0].status_code == 409
    assert db.get_book_by_id(book.id).status == "pending"


def test_whisper_cancel_cannot_ack_after_rerun_publishes(flask_app, db, tmp_path, audio_pipeline):
    make_transcriber, audio, provider, _ = audio_pipeline
    provider.transcribe.return_value = [{"start": 0.25, "end": 1, "text": "First middle audio part"}]
    book = db.save_book(Book(abs_id="fixture-audio", title="Fixture Book", status="pending", ebook_filename="fixture.epub"))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    earlier, replacement = [{"char": 0, "ts": 0.0}, {"char": 30, "ts": 9.0}], [{"char": 0, "ts": 0.25}, {"char": 30, "ts": 8.25}]
    alignment._save_alignment(book.id, earlier)
    alignment._generate_alignment_map = Mock(return_value=replacement)
    saved, release = threading.Event(), threading.Event()
    save = alignment._save_alignment

    def paused_after_save(*args, **kwargs):
        save(*args, **kwargs)
        saved.set()
        assert release.wait(10)

    alignment._save_alignment = paused_after_save
    worker.check_pending_jobs()
    assert saved.wait(10)
    responses = []
    request = threading.Thread(
        target=lambda: responses.append(flask_app.test_client().post(f"/api/cancel-transcription/{book.id}"))
    )
    request.start()
    request.join(0.5)
    release.set()
    request.join(10)
    finish(worker)

    cancelled = responses[0].status_code == 200
    assert alignment._get_alignment(book.id) == (earlier if cancelled else replacement)
    assert db.get_book_by_id(book.id).status == "active"


def test_storyteller_cancel_before_publish_keeps_earlier_map(flask_app, db, tmp_path, audio_pipeline, monkeypatch):
    monkeypatch.setenv("STORYTELLER_ASSETS_DIR", str(tmp_path))
    make_transcriber, audio, _, _ = audio_pipeline
    book = db.save_book(Book(
        abs_id="fixture-audio", title="Fixture Book", status="pending", ebook_filename="fixture.epub", storyteller_uuid="st-1",
    ))
    worker, alignment = configure_worker(flask_app, db, tmp_path, make_transcriber, audio)
    worker.storyteller_client = Mock()
    worker.storyteller_client.get_word_timeline_chapters.return_value = [
        {"words": [{"startTime": 0.25, "word": "First"}, {"startTime": 8.25, "word": "part"}]}
    ]
    earlier = [{"char": 0, "ts": 0.0}, {"char": 30, "ts": 9.0}]
    alignment._save_alignment(book.id, earlier)
    alignment._generate_alignment_map = Mock(return_value=[{"char": 0, "ts": 0.25}, {"char": 30, "ts": 8.25}])
    paused, release = threading.Event(), threading.Event()
    align = worker._phase_alignment

    def paused_before_publish(*args, **kwargs):
        paused.set()
        assert release.wait(10)
        align(*args, **kwargs)

    worker._phase_alignment = paused_before_publish
    worker.check_pending_jobs()
    assert paused.wait(10)
    response = flask_app.test_client().post(f"/api/cancel-transcription/{book.id}")
    release.set()
    finish(worker)

    assert response.status_code == 200
    assert alignment._get_alignment(book.id) == earlier
    assert db.get_book_by_id(book.id).status == "active"


def test_whisper_settings_sample_uses_draft(flask_app, monkeypatch):
    import wave

    monkeypatch.setenv("WHISPER_MODEL", "tiny")
    backend = Mock()
    backend.backend_description.return_value = "Whisper fixture"

    def transcribe(path):
        with wave.open(str(path)) as sample:
            assert (sample.getnchannels(), sample.getframerate(), sample.getnframes()) == (1, 16000, 16000)
        return []

    backend.transcribe.side_effect = transcribe
    factory = Mock(return_value=backend)
    monkeypatch.setattr("src.utils.transcription_providers.LocalWhisperProvider", factory)

    response = flask_app.test_client().post("/api/transcription/test", json={"WHISPER_MODEL": "small"})
    assert response.json == {"success": True, "detail": "Sample processed by Whisper fixture."}
    assert factory.call_args.args[0]["WHISPER_MODEL"] == "small"
    backend.transcribe.assert_called_once()


def test_reader_migration_preserves_legacy_book_and_job(tmp_path):
    import sqlite3

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from alembic import command

    path = tmp_path / "legacy.db"
    original = DatabaseService(str(path))
    original.db_manager.close()
    with sqlite3.connect(path) as connection:
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
        command.downgrade(config, "dbdc48aef67e")
        connection.execute("INSERT INTO books (id, title) VALUES (7, 'Legacy fixture')")
        connection.execute("INSERT INTO jobs (id, abs_id, book_id) VALUES (8, 'legacy-audio', 7)")
        connection.execute(
            "INSERT INTO hardcover_details (book_id, hardcover_book_id, hardcover_edition_id, hardcover_user_book_read_id) "
            "VALUES (7, '15', '22', 99)"
        )

    migrated = DatabaseService(str(path))
    try:
        with sqlite3.connect(path) as connection:
            head = ScriptDirectory.from_config(config).get_current_head()
            assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == (head,)
            assert connection.execute("SELECT count(*) FROM bookfusion_progress_links").fetchone() == (0,)
            link = migrated.get_hardcover_details(7)
            assert (link.hardcover_book_id, link.hardcover_edition_id, link.hardcover_user_book_read_id) == ("15", "22", 99)
            assert not link.has_pending_sync
            assert connection.execute("SELECT title FROM books WHERE id = 7").fetchone() == ("Legacy fixture",)
            assert connection.execute("SELECT book_id, phase FROM jobs WHERE id = 8").fetchone() == (7, None)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        migrated.db_manager.close()
