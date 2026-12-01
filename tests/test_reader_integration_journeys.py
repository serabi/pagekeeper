import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup
from test_libby_client import VALID_TOKEN, make_response
from test_transcriber_cache_logic import audio_pipeline

from src.api.libby_client import LibbyClient
from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails, State
from src.services.alignment_service import AlignmentService
from src.services.background_job_service import BackgroundJobService
from src.services.libby_service import LibbyService
from src.sync_clients.libby_sync_client import LibbySyncClient
from src.sync_clients.sync_client_interface import SyncResult
from src.sync_manager import SyncManager
from src.utils.settings_crypto import reset_settings_crypto


@pytest.fixture
def db(tmp_path):
    database = DatabaseService(str(tmp_path / "reader.db"))
    yield database
    database.db_manager.close()


def test_libby_pair_match_progress_return_and_reconnect(flask_app, db, monkeypatch):
    monkeypatch.setenv("PAGEKEEPER_SETTINGS_ENCRYPTION_KEY", "fixture-key-not-a-real-secret")
    reset_settings_crypto()
    for key in ("LIBBY_IDENTITY_TOKEN", "LIBBY_SYNC_TOKEN", "LIBBY_DEVICE_ID"):
        monkeypatch.setenv(key, "")
    monkeypatch.setenv("LIBBY_ENABLED", "false")
    monkeypatch.setenv("LIBBY_POLL_MINS", "10")
    monkeypatch.setattr("src.blueprints.settings_bp.get_update_status", lambda: (None, False))

    client = LibbyClient(db)
    metadata = Mock()
    metadata.get_media.side_effect = lambda title_id: {"isbn": "9780000000001"} if title_id == "audio" else {}
    metadata.extract_isbns.side_effect = lambda media: [media["isbn"]] if media else []
    metadata.extract_cover.return_value = None
    libby = LibbyService(db, client, metadata)
    poller = LibbySyncClient(client, Mock(), libby)
    container = flask_app.config["container"]
    monkeypatch.setattr(container, "libby_client", lambda: client)
    monkeypatch.setattr(container, "libby_sync_client", lambda: poller)
    monkeypatch.setattr(container, "libby_service", lambda: libby)
    flask_app.config["database_service"] = db

    ebook = db.save_book(Book(title="Ebook Fixture", author="Fixture", sync_mode="ebook_only", status="active"))
    audio = db.save_book(Book(title="Audio Fixture", author="Fixture", status="active"))
    db.save_hardcover_details(HardcoverDetails(book_id=audio.id, isbn="978-0-00-000000-1"))
    shelf = {
        "cards": [{"id": "card"}],
        "loans": [
            {"id": "ebook", "cardId": "card", "title": "Unmatched Fixture", "firstCreatorName": "Fixture"},
            {"id": "audio", "cardId": "card", "title": audio.title, "firstCreatorName": audio.author,
             "type": {"id": "audiobook"}},
        ],
        "holds": [{"id": "hold", "cardId": "card", "title": "Hold Fixture"}],
    }
    upstream = []
    payload = {"shelf": shelf}

    def get(url, **kwargs):
        upstream.append(("GET", url, kwargs["headers"]["Authorization"]))
        return make_response(200, payload["shelf"])

    def request(method, url, **kwargs):
        if url.endswith("/chip/sync"):
            return get(url, **kwargs)
        assert method == "GET"
        assert kwargs["headers"]["Authorization"] == "Bearer " + VALID_TOKEN
        upstream.append((method, url, "browser"))
        return make_response(200, {"position": {"percentageOfBook": 0.42}})

    def post(url, **kwargs):
        upstream.append(("POST", url, kwargs.get("headers", {}).get("Authorization")))
        if "/chip?" in url:
            return make_response(200, {"identity": "owned-fixture", "chip": "fixture"})
        return make_response(200, {"result": "synchronized"})

    monkeypatch.setattr(client.session, "get", get)
    monkeypatch.setattr(client.session, "request", request)
    monkeypatch.setattr(client.session, "post", post)
    web = flask_app.test_client()

    try:
        settings = BeautifulSoup(web.get("/settings").data, "html.parser")
        assert settings.select_one("#panel-libby .sub-section > .sub-section-body label[for=libby_setup_code]")
        assert settings.select_one("#libby_connect_result[role=status]")
        assert web.post("/api/libby/connect", json={"code": "12345678"}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        paired = web.post("/api/libby/connect", json={"code": "12345678"}).get_json()
        assert paired["success"] and paired["loan_count"] == 2
        assert "progress access is off" in paired["positions"]
        assert db.get_setting("LIBBY_ENABLED") == "true"
        assert client.check_connection()
        before = len(upstream)
        assert web.post("/api/libby/status").get_json()["loan_count"] == 2
        assert len(upstream) == before + 1
        assert web.get("/api/libby/status", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403

        # Parse the actual review controls, then submit the form's route.
        inbox = BeautifulSoup(web.get("/suggestions").data, "html.parser")
        match = next(control for control in inbox.select('button[value=match]')
                     if "Unmatched Fixture" in control.find_parent("li").text)
        assert match and "Ebook Fixture" in match.find_parent("form").text
        assert match["aria-label"] == "Match book for Unmatched Fixture by Fixture"
        action = match.find_parent("form")["action"]
        assert web.post(
            action, data={"action": "match", "book_id": ebook.id},
            headers={"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
        ).status_code == 302
        assert b"Change match" in web.get("/suggestions").data
        add = inbox.select_one('button[value=add]')
        assert add["aria-label"] == "Add to Want to Read (Hold Fixture)"
        dismiss = add.find_parent("form").select_one('button[value=dismiss_hold]')
        assert dismiss["aria-label"] == "Dismiss Hold Fixture"
        assert dismiss["type"] == "button" and dismiss.has_attr("data-libby-confirm")
        assert web.post(add.find_parent("form")["action"], data={"action": "add"}).status_code == 302
        assert [item.title for item in db.get_tbr_items()] == ["Hold Fixture"]
        unlinked_form = BeautifulSoup(web.get("/suggestions?unlinked=1").data, "html.parser").select_one(
            "button[value=match]").find_parent("form")
        hidden = {field["name"]: field["value"] for field in unlinked_form.select("input[type=hidden]")}
        failed = web.post(unlinked_form["action"], data={**hidden, "action": "match"})
        assert failed.headers["Location"].endswith("unlinked=1")
        assert "could not be updated" in web.get(failed.headers["Location"]).get_data(as_text=True)

        progress = web.post("/api/libby/connect", json={"token": VALID_TOKEN}).get_json()
        assert "Reading progress fetched" in progress["positions"]
        assert progress["last_position_success"]
        assert libby.loan_keys(audio.id) == ["card-audio"]
        assert poller.fetch_bulk_state()["card-audio"]["pct"] == 0.42

        # Exercise normal book dispatch with a percentage-capable follower and an exact-location follower.
        manager = SyncManager.__new__(SyncManager)
        manager.database_service = db
        manager.alignment_service = None
        manager.ebook_parser = Mock()
        manager.sync_delta_between_clients = 0.02
        follower = Mock()
        follower.get_supported_sync_types.return_value = {"ebook", "audiobook"}
        follower.accepts_unaligned_progress = True
        follower.get_service_state.return_value = None
        follower.update_progress.return_value = SyncResult(0.42, True, {"pct": 0.42})
        exact = Mock()
        exact.get_supported_sync_types.return_value = {"ebook"}
        exact.get_service_state.return_value = None
        exact.accepts_unaligned_progress = False
        manager._setup_sync_clients({"Libby": poller, "Hardcover": follower, "KoSync": exact})
        for book in (ebook, audio):
            db.save_state(State(book_id=book.id, abs_id=f"book-{book.id}", client_name="libby", percentage=0.3))
            manager._sync_single_book(book, {"Libby": poller.fetch_bulk_state()})
            stored = next(state for state in db.get_states_for_book(book.id) if state.client_name == "libby")
            assert (stored.percentage, stored.xpath, stored.cfi, stored.timestamp) == (0.42, None, None, None)
        assert follower.update_progress.call_count == 2
        assert all(call.args[1].locator_result.percentage == 0.42 and call.args[1].txt is None
                   for call in follower.update_progress.call_args_list)
        exact.update_progress.assert_not_called()

        # A malformed or expired snapshot cannot end a real loan. Honor backoff and cache a true empty shelf.
        with monkeypatch.context() as clock:
            start = time.time() + 700
            now = [start]
            clock.setattr("src.sync_clients.libby_sync_client.time.time", lambda: now[0])
            payload["shelf"] = {"cards": shelf["cards"], "result": "missing_chip"}
            assert poller.fetch_bulk_state() is None
            assert libby.loan_keys(ebook.id) == ["card-ebook"]
            count = len(upstream)
            assert poller.fetch_bulk_state() is None
            assert len(upstream) == count
            now[0] += 61
            payload["shelf"] = {**shelf, "loans": []}
            assert poller.fetch_bulk_state() == {}
            count = len(upstream)
            assert poller.fetch_bulk_state() == {}
            assert len(upstream) == count
        assert libby.loan_keys(ebook.id) == []
        assert len(db.get_reading_journals(ebook.id)) == 1
        assert db.get_book_by_id(ebook.id).status == "active"

        assert web.post("/api/libby/positions/remove").get_json()["has_setup_code"]
        assert not client.identity_token
        assert web.post("/api/libby/connect", json={"code": "12345678"}).get_json()["success"]
        assert web.post("/api/libby/connect", json={"token": VALID_TOKEN}).get_json()["success"]
        assert web.post("/api/libby/disconnect").get_json()["success"]
        revocations = [(url, token) for method, url, token in upstream if method == "POST" and url.endswith("/chip/revoke")]
        assert [token for _, token in revocations] == ["Bearer owned-fixture"]
    finally:
        reset_settings_crypto()


def test_libby_disconnect_forgets_credentials_when_remote_revocation_fails(flask_app, db, monkeypatch):
    monkeypatch.setenv("LIBBY_SYNC_TOKEN", "setup-chip")
    monkeypatch.setenv("LIBBY_IDENTITY_TOKEN", VALID_TOKEN)
    monkeypatch.setenv("LIBBY_DEVICE_ID", "device")
    monkeypatch.setenv("LIBBY_ENABLED", "true")
    client = LibbyClient(db)
    revoke = Mock(return_value=make_response(503))
    monkeypatch.setattr(client.session, "post", revoke)
    poller = LibbySyncClient(client, Mock())
    monkeypatch.setattr(flask_app.config["container"], "libby_sync_client", lambda: poller)

    response = flask_app.test_client().post("/api/libby/disconnect")

    assert response.status_code == 200
    result = response.get_json()
    assert result["success"] and not result["enabled"]
    assert not result["has_setup_code"] and not result["has_browser_access"]
    assert "Remove PageKeeper" in result["detail"]
    for key in ("LIBBY_SYNC_TOKEN", "LIBBY_IDENTITY_TOKEN", "LIBBY_DEVICE_ID"):
        assert db.get_setting(key) == ""
    revoke.assert_called_once()
    assert revoke.call_args.kwargs["headers"]["Authorization"] == "Bearer setup-chip"


@pytest.mark.parametrize("headers", [
    {"Origin": "http://other.example"},
    {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
@pytest.mark.parametrize(("route", "form"), [
    ("/api/cancel-transcription/1", {}),
    ("/suggestions/libby/1", {"action": "dismiss_hold"}),
])
def test_reader_post_rejects_cross_site_request(flask_app, route, form, headers):
    web = flask_app.test_client()
    with web.session_transaction() as session:
        session["is_admin"] = True

    assert web.post(route, data=form, headers=headers).status_code == 403


@pytest.mark.parametrize(("outcome", "message"), [
    ("disconnected", "Connect Libby"),
    ("backoff", "Refresh is paused"),
    ("cooldown", "Refresh is paused"),
    ("upstream", "Shelf refresh failed"),
    ("inbox", "could not update the inbox"),
    ("refreshed", "Shelf refreshed"),
])
def test_manual_libby_refresh_reports_outcome(flask_app, db, monkeypatch, outcome, message):
    monkeypatch.setenv("LIBBY_SYNC_TOKEN", "setup-chip")
    monkeypatch.setenv("LIBBY_ENABLED", "false" if outcome == "disconnected" else "true")
    client = LibbyClient(db)
    loans = Mock(return_value=None if outcome == "upstream" else [])
    monkeypatch.setattr(client, "get_active_loans", loans)
    service = Mock(db=db)
    if outcome == "inbox":
        service.refresh.side_effect = RuntimeError("Could not write review items")
    poller = LibbySyncClient(client, Mock(), service)
    if outcome == "backoff":
        poller._retry_after_until = time.time() + 60
    if outcome == "cooldown":
        poller._disabled_until = time.time() + 60
    monkeypatch.setattr(flask_app.config["container"], "libby_sync_client", lambda: poller)
    web = flask_app.test_client()

    assert web.get("/api/libby/status").get_json()["success"]
    loans.assert_not_called()

    result = web.post("/api/libby/status").get_json()
    if outcome == "refreshed":
        assert result["success"]
        assert message in result["shelf"]
    else:
        assert not result["success"]
        assert message in result["detail"]
    assert loans.call_count == int(outcome in {"upstream", "inbox", "refreshed"})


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


def test_whisper_settings_sample_uses_draft_and_rejects_incomplete_save(flask_app, monkeypatch):
    import wave

    monkeypatch.setenv("TRANSCRIPTION_PROVIDER", "local")
    monkeypatch.setenv("WHISPER_CPP_URL", "")
    monkeypatch.setattr("src.blueprints.settings_bp.get_update_status", lambda: (None, False))
    backend = Mock()
    backend.get_name.return_value = "Whisper fixture"

    def transcribe(path):
        with wave.open(str(path)) as sample:
            assert (sample.getnchannels(), sample.getframerate(), sample.getnframes()) == (1, 16000, 16000)
        return []

    backend.transcribe.side_effect = transcribe
    factory = Mock(return_value=backend)
    monkeypatch.setattr("src.utils.transcription_providers.get_transcription_provider", factory)

    web = flask_app.test_client()
    response = web.post("/api/transcription/test", json={
        "TRANSCRIPTION_PROVIDER": "whispercpp",
        "WHISPER_CPP_URL": "http://whisper-fixture.invalid/audio/transcriptions",
    })
    assert response.json == {"success": True, "detail": "Sample processed by Whisper fixture."}
    assert factory.call_args.args[0]["TRANSCRIPTION_PROVIDER"] == "whispercpp"
    backend.transcribe.assert_called_once()
    db = flask_app.config["container"].mock_database_service
    db.set_setting.reset_mock()
    response = web.post("/settings", data={"TRANSCRIPTION_PROVIDER": "whispercpp", "WHISPER_CPP_URL": ""})
    assert response.status_code == 400
    db.set_setting.assert_not_called()
    settings = BeautifulSoup(response.data, "html.parser")
    assert settings.select_one('select[name=WHISPER_DEVICE] option[value=auto]')
    assert "full HTTP or HTTPS" in settings.get_text()


def test_whisper_sample_failure_log_hides_draft_key(flask_app, monkeypatch, caplog):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    backend = Mock()
    backend.transcribe.side_effect = RuntimeError("rejected key dg-draft-fixture")
    monkeypatch.setattr("src.utils.transcription_providers.get_transcription_provider", Mock(return_value=backend))

    response = flask_app.test_client().post("/api/transcription/test", json={
        "TRANSCRIPTION_PROVIDER": "deepgram", "DEEPGRAM_API_KEY": "dg-draft-fixture",
    })

    assert response.status_code == 502
    assert "rejected key ***" in caplog.text
    assert "dg-draft-fixture" not in caplog.text


def test_whisper_sample_failure_log_hides_url_encoded_draft_key(flask_app, monkeypatch, caplog):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    backend = Mock()
    backend.transcribe.side_effect = RuntimeError("rejected key dg%2Bdraft%2Ffixture")
    monkeypatch.setattr("src.utils.transcription_providers.get_transcription_provider", Mock(return_value=backend))

    response = flask_app.test_client().post("/api/transcription/test", json={
        "TRANSCRIPTION_PROVIDER": "deepgram", "DEEPGRAM_API_KEY": "dg+draft/fixture",
    })

    assert response.status_code == 502
    assert "rejected key ***" in caplog.text
    assert "dg%2Bdraft%2Ffixture" not in caplog.text


def test_reader_migration_preserves_legacy_libby_match_and_job(tmp_path):
    import sqlite3

    from alembic.config import Config

    from alembic import command

    path = tmp_path / "legacy.db"
    original = DatabaseService(str(path))
    original.db_manager.close()
    with sqlite3.connect(path) as connection:
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
        command.downgrade(config, "dbdc48aef67e")
        connection.execute("INSERT INTO books (id, title, libby_psn_key) VALUES (7, 'Legacy fixture', 'legacy-loan')")
        connection.execute("INSERT INTO jobs (id, abs_id, book_id) VALUES (8, 'legacy-audio', 7)")

    migrated = DatabaseService(str(path))
    try:
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT version_num FROM alembic_version").fetchone() == ("9ef1b0c6ce28",)
            assert connection.execute("SELECT book_id, journalled_seconds, active FROM libby_loans").fetchone() == (7, None, 1)
            assert connection.execute("SELECT title, libby_psn_key FROM books WHERE id = 7").fetchone() == (
                "Legacy fixture", "legacy-loan"
            )
            assert connection.execute("SELECT book_id, phase FROM jobs WHERE id = 8").fetchone() == (7, None)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        migrated.db_manager.close()
