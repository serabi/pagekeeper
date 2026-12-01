"""Tests for BackgroundJobService — focused on error paths and job lifecycle."""

import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from src.db.models import Job
from src.services.alignment_service import AlignmentService
from src.services.background_job_service import BackgroundJobService
from src.services.storyteller_submission_service import StorytellerDeferral


def _make_service(**overrides):
    """Create a BackgroundJobService with mock dependencies."""
    defaults = dict(
        database_service=Mock(),
        abs_client=Mock(),
        grimmory_client=Mock(),
        ebook_parser=Mock(),
        transcriber=Mock(),
        alignment_service=Mock(),
        library_service=Mock(),
        storyteller_client=None,
        storyteller_submission_service=None,
        epub_cache_dir="/tmp/epub_cache",
        data_dir="/tmp/data",
        books_dir="/tmp/books",
    )
    defaults.update(overrides)
    return BackgroundJobService(**defaults)


def _make_book(**kwargs):
    """Create a mock book object with sensible defaults."""
    book = Mock()
    book.id = kwargs.get("id", 1)
    book.abs_id = kwargs.get("abs_id", "abs-123")
    book.title = kwargs.get("title", "Test Book")
    book.status = kwargs.get("status", "pending")
    book.ebook_filename = kwargs.get("ebook_filename", "test.epub")
    book.storyteller_uuid = kwargs.get("storyteller_uuid", None)
    book.kosync_doc_id = kwargs.get("kosync_doc_id", None)
    book.original_ebook_filename = kwargs.get("original_ebook_filename", None)
    book.transcript_file = kwargs.get("transcript_file", None)
    book.grimmory_audio_source_id = kwargs.get("grimmory_audio_source_id", None)
    return book


def _make_job(**kwargs):
    """Create a mock job object."""
    job = Mock(spec=Job)
    job.retry_count = kwargs.get("retry_count", 0)
    job.last_attempt = kwargs.get("last_attempt", 0)
    job.last_error = kwargs.get("last_error", None)
    job.progress = kwargs.get("progress", 0.0)
    job.book_id = kwargs.get("book_id", 1)
    job.abs_id = kwargs.get("abs_id", "abs-123")
    return job


# ---------------------------------------------------------------------------
# check_pending_jobs
# ---------------------------------------------------------------------------


class TestCheckPendingJobs:
    def test_no_pending_or_failed_jobs(self):
        db = Mock()
        db.get_books_by_status.return_value = []
        service = _make_service(database_service=db)

        service.check_pending_jobs()

        # Called for "pending", then "failed_retry_later"
        assert db.get_books_by_status.call_count == 2
        db.save_book.assert_not_called()
        db.save_job.assert_not_called()

    def test_skips_if_thread_alive(self):
        db = Mock()
        service = _make_service(database_service=db)
        service._job_thread = Mock()
        service._job_thread.is_alive.return_value = True

        service.check_pending_jobs()

        db.get_books_by_status.assert_not_called()

    def test_starts_thread_for_pending_book(self):
        book = _make_book()
        db = Mock()
        db.get_books_by_status.return_value = [book]
        db.get_latest_job.return_value = None
        service = _make_service(database_service=db)

        with patch("threading.Thread") as mock_thread:
            mock_instance = Mock()
            mock_thread.return_value = mock_instance
            mock_instance.is_alive.return_value = False

            service.check_pending_jobs()

            assert book.status == "processing"
            assert db.save_job.call_args.kwargs == {"book_status": "processing"}
            mock_thread.assert_called_once()
            mock_instance.start.assert_called_once()

    def test_retry_respects_max_retries(self):
        """Books at max retries are skipped."""
        book = _make_book(status="failed_retry_later")
        job = _make_job(retry_count=5, last_attempt=0)

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: (
            [] if s == "pending" else [book] if s == "failed_retry_later" else []
        )
        db.get_latest_job.return_value = job

        service = _make_service(database_service=db)

        with patch.dict("os.environ", {"JOB_MAX_RETRIES": "5"}):
            service.check_pending_jobs()

        db.save_book.assert_not_called()

    def test_retry_respects_delay(self):
        """Books within retry delay window are skipped."""
        book = _make_book(status="failed_retry_later")
        job = _make_job(retry_count=1, last_attempt=time.time())  # just now

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: (
            [] if s == "pending" else [book] if s == "failed_retry_later" else []
        )
        db.get_latest_job.return_value = job

        service = _make_service(database_service=db)

        with patch.dict("os.environ", {"JOB_RETRY_DELAY_MINS": "15"}):
            service.check_pending_jobs()

        db.save_book.assert_not_called()

    def test_retry_picks_up_eligible_book(self):
        """Book past retry delay and under max retries gets picked up."""
        book = _make_book(status="failed_retry_later")
        job = _make_job(retry_count=1, last_attempt=time.time() - 3600)

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: (
            [] if s == "pending" else [book] if s == "failed_retry_later" else []
        )
        db.get_latest_job.return_value = job

        service = _make_service(database_service=db)

        with (
            patch("threading.Thread") as mock_thread,
            patch.dict("os.environ", {"JOB_MAX_RETRIES": "5", "JOB_RETRY_DELAY_MINS": "15"}),
        ):
            mock_instance = Mock()
            mock_thread.return_value = mock_instance
            mock_instance.is_alive.return_value = False

            service.check_pending_jobs()

            assert book.status == "processing"
            mock_instance.start.assert_called_once()

    def test_preserves_existing_retry_count(self):
        """When creating a job record for a pending book with existing job, retry_count is preserved."""
        book = _make_book()
        existing_job = _make_job(retry_count=3)

        db = Mock()
        db.get_books_by_status.return_value = [book]
        db.get_latest_job.return_value = existing_job

        service = _make_service(database_service=db)

        with patch("threading.Thread") as mock_thread:
            mock_instance = Mock()
            mock_thread.return_value = mock_instance
            mock_instance.is_alive.return_value = False

            service.check_pending_jobs()

            saved_job = db.save_job.call_args[0][0]
            assert saved_job.retry_count == 3


# ---------------------------------------------------------------------------
# _run_background_job
# ---------------------------------------------------------------------------


def _recorded_failure(db):
    session = db.get_session.return_value.__enter__.return_value
    status = session.query.return_value.filter_by.return_value.update.call_args[0][0]["status"]
    return session.add.call_args[0][0], status


class TestRunBackgroundJob:
    def test_success_flow(self):
        """All three phases succeed — book becomes active."""
        book = _make_book()
        db = Mock()
        job = _make_job()
        db.get_latest_job.return_value = job
        service = _make_service(database_service=db)

        service._phase_acquire_epub = Mock(return_value=(Path("/tmp/test.epub"), {}))
        service._phase_transcription = Mock(return_value=("transcript", "WHISPER", "text", []))
        service._phase_alignment = Mock()

        service._run_background_job(book)

        service._phase_acquire_epub.assert_called_once()
        service._phase_transcription.assert_called_once()
        service._phase_alignment.assert_called_once()

    def test_storyteller_deferral_does_not_increment_retry(self):
        """StorytellerDeferral sets failed_retry_later without incrementing retry_count."""
        book = _make_book()
        db = MagicMock()
        existing_job = _make_job(retry_count=2, progress=0.3)
        db.get_latest_job.return_value = existing_job
        service = _make_service(database_service=db)

        service._phase_acquire_epub = Mock(side_effect=StorytellerDeferral("waiting"))

        service._run_background_job(book)

        saved_job, status = _recorded_failure(db)
        assert status == "failed_retry_later"
        assert saved_job.retry_count == 2  # not incremented

    def test_exception_increments_retry_count(self):
        """Generic exception increments retry_count."""
        book = _make_book()
        db = MagicMock()
        existing_job = _make_job(retry_count=1, progress=0.1)
        db.get_latest_job.return_value = existing_job
        service = _make_service(database_service=db)

        service._phase_acquire_epub = Mock(side_effect=RuntimeError("disk full"))

        with patch.dict("os.environ", {"JOB_MAX_RETRIES": "5"}):
            service._run_background_job(book)

        saved_job, status = _recorded_failure(db)
        assert status == "failed_retry_later"
        assert saved_job.retry_count == 2
        assert saved_job.last_error == "PageKeeper could not prepare or align this book. Check the sources and retry."

    def test_max_retries_marks_permanent_failure(self):
        """Hitting max retries sets status to failed_permanent."""
        book = _make_book()
        db = MagicMock()
        existing_job = _make_job(retry_count=4, progress=0.5)
        db.get_latest_job.return_value = existing_job
        service = _make_service(database_service=db)

        service._phase_acquire_epub = Mock(side_effect=RuntimeError("always fails"))

        with patch.dict("os.environ", {"JOB_MAX_RETRIES": "5"}):
            service._run_background_job(book)

        assert _recorded_failure(db)[1] == "failed_permanent"

    def test_max_retries_preserves_audio_checkpoint_for_manual_retry(self):
        book = _make_book(abs_id="abc-456")
        db = MagicMock()
        db.get_latest_job.return_value = _make_job(retry_count=4)
        service = _make_service(database_service=db)
        service._phase_acquire_epub = Mock(side_effect=RuntimeError("fail"))

        with patch.dict("os.environ", {"JOB_MAX_RETRIES": "5"}):
            service._run_background_job(book)

        service.transcriber.discard_audio_checkpoint.assert_not_called()

    def test_exception_with_no_existing_job(self):
        """When get_latest_job returns None, retry_count starts from 0."""
        book = _make_book()
        db = MagicMock()
        db.get_latest_job.return_value = None
        service = _make_service(database_service=db)

        service._phase_acquire_epub = Mock(side_effect=RuntimeError("oops"))

        with patch.dict("os.environ", {"JOB_MAX_RETRIES": "5"}):
            service._run_background_job(book)

        saved_job, status = _recorded_failure(db)
        assert saved_job.retry_count == 1
        assert status == "failed_retry_later"


# ---------------------------------------------------------------------------
# cleanup_stale_jobs
# ---------------------------------------------------------------------------


class TestCleanupStaleJobs:
    def test_resets_crashed_books(self):
        crashed_book = _make_book(status="crashed")
        db = Mock()
        db.get_books_by_status.side_effect = lambda s: [crashed_book] if s == "crashed" else []
        service = _make_service(database_service=db)

        service.cleanup_stale_jobs()

        assert crashed_book.status == "active"
        db.save_book.assert_called_with(crashed_book)

    def test_recovers_processing_book_with_alignment(self):
        """Processing book with existing alignment is set to active."""
        book = _make_book(status="processing")
        alignment = Mock()
        alignment.has_alignment.return_value = True

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: [book] if s == "processing" else []
        service = _make_service(database_service=db, alignment_service=alignment)

        service.cleanup_stale_jobs()

        assert book.status == "active"

    def test_recovers_processing_book_without_alignment(self):
        """Processing book without alignment is set to failed_retry_later with a job record."""
        book = _make_book(status="processing")
        existing_job = _make_job(retry_count=2)

        alignment = Mock()
        alignment.has_alignment.return_value = False

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: [book] if s == "processing" else []
        db.get_latest_job.return_value = existing_job
        service = _make_service(database_service=db, alignment_service=alignment)

        service.cleanup_stale_jobs()

        assert db.save_job.call_args.kwargs == {"book_status": "failed_retry_later"}
        saved_job = db.save_job.call_args[0][0]
        assert saved_job.retry_count == 2
        assert saved_job.last_error.startswith("Interrupted by restart.")

    def test_processing_book_no_existing_job_gets_zero_retries(self):
        """Processing book without existing job record gets retry_count=0."""
        book = _make_book(status="processing")
        alignment = Mock()
        alignment.has_alignment.return_value = False

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: [book] if s == "processing" else []
        db.get_latest_job.return_value = None
        service = _make_service(database_service=db, alignment_service=alignment)

        service.cleanup_stale_jobs()

        saved_job = db.save_job.call_args[0][0]
        assert saved_job.retry_count == 0

    def test_exception_in_cleanup_is_caught(self):
        """Errors during cleanup are logged, not raised."""
        db = Mock()
        db.get_books_by_status.side_effect = RuntimeError("db gone")
        service = _make_service(database_service=db)

        # Should not raise
        service.cleanup_stale_jobs()

    def test_failed_permanent_with_alignment_becomes_active(self):
        """Even failed_permanent books become active if alignment data exists."""
        book = _make_book(status="failed_permanent")
        alignment = Mock()
        alignment.has_alignment.return_value = True

        db = Mock()
        db.get_books_by_status.side_effect = lambda s: [book] if s == "failed_permanent" else []
        service = _make_service(database_service=db, alignment_service=alignment)

        service.cleanup_stale_jobs()

        assert book.status == "active"


# ---------------------------------------------------------------------------
# prune_hardcover_sync_logs
# ---------------------------------------------------------------------------


class TestPruneHardcoverSyncLogs:
    def test_prune_calls_db(self):
        db = Mock()
        db.prune_hardcover_sync_logs.return_value = 5
        service = _make_service(database_service=db)

        with patch.dict("os.environ", {"HARDCOVER_LOG_RETENTION_DAYS": "30"}):
            service.prune_hardcover_sync_logs()

        db.prune_hardcover_sync_logs.assert_called_once()

    def test_prune_zero_deleted_no_error(self):
        db = Mock()
        db.prune_hardcover_sync_logs.return_value = 0
        service = _make_service(database_service=db)

        service.prune_hardcover_sync_logs()

        db.prune_hardcover_sync_logs.assert_called_once()

    def test_prune_exception_is_caught(self):
        db = Mock()
        db.prune_hardcover_sync_logs.side_effect = RuntimeError("db locked")
        service = _make_service(database_service=db)

        # Should not raise
        service.prune_hardcover_sync_logs()


# ---------------------------------------------------------------------------
# _phase_acquire_epub
# ---------------------------------------------------------------------------


class TestPhaseAcquireEpub:
    def test_library_service_failure_falls_back(self):
        """If library_service.acquire_ebook raises, falls back to get_local_epub."""
        book = _make_book()
        db = Mock()
        lib = Mock()
        lib.acquire_ebook.side_effect = RuntimeError("nfs down")
        abs_client = Mock()
        abs_client.get_item_details.return_value = {"some": "details"}
        ebook_parser = Mock()
        ebook_parser.get_kosync_id.return_value = None

        service = _make_service(
            database_service=db,
            abs_client=abs_client,
            library_service=lib,
            ebook_parser=ebook_parser,
        )

        with patch("src.services.background_job_service.get_local_epub", return_value="/tmp/test.epub"):
            epub_path, details = service._phase_acquire_epub(book, Mock())

        assert epub_path == Path("/tmp/test.epub")

    def test_no_epub_found_raises(self):
        """FileNotFoundError when no epub source works."""
        book = _make_book()
        abs_client = Mock()
        abs_client.get_item_details.return_value = {}
        service = _make_service(abs_client=abs_client, library_service=None)

        with patch("src.services.background_job_service.get_local_epub", return_value=None):
            with pytest.raises(FileNotFoundError, match="Could not locate"):
                service._phase_acquire_epub(book, Mock())

    def test_kosync_lock_failure_is_caught(self):
        """Failure to lock KOSync ID is caught, not raised."""
        book = _make_book(kosync_doc_id=None)
        abs_client = Mock()
        abs_client.get_item_details.return_value = {"id": "test"}  # truthy so library_service is used
        lib = Mock()
        lib.acquire_ebook.return_value = "/tmp/test.epub"
        ebook_parser = Mock()
        ebook_parser.get_kosync_id.side_effect = RuntimeError("epub corrupt")
        db = Mock()

        service = _make_service(
            database_service=db,
            abs_client=abs_client,
            library_service=lib,
            ebook_parser=ebook_parser,
        )

        epub_path, _ = service._phase_acquire_epub(book, Mock())

        assert epub_path == Path("/tmp/test.epub")
        assert book.kosync_doc_id is None  # not set due to error


# ---------------------------------------------------------------------------
# _phase_alignment
# ---------------------------------------------------------------------------


class TestPhaseAlignment:
    def test_storyteller_native_publishes_map_with_book(self, db):
        """STORYTELLER_NATIVE saves the phase 2 map in the finishing transaction."""
        book = _save_book(db, status="processing")
        alignment = AlignmentService(db, Mock())
        service = _make_service(database_service=db, alignment_service=alignment)
        alignment_map = [{"char": 0, "ts": 0.0}, {"char": 4, "ts": 1.0}]

        service._phase_alignment(
            book, "abs-123", "Test", Path("/tmp/t.epub"), alignment_map, "STORYTELLER_NATIVE", "text", [], Mock(),
        )

        assert db.get_book_by_id(book.id).status == "active"
        assert alignment._get_alignment(book.id) == alignment_map

    def test_no_transcript_raises(self):
        """No transcript with non-Storyteller source raises."""
        service = _make_service()
        with pytest.raises(Exception, match="Failed to generate transcript"):
            service._phase_alignment(
                _make_book(),
                "abs-123",
                "Test",
                Path("/tmp/t.epub"),
                None,
                "WHISPER",
                "text",
                [],
                Mock(),
            )

    def test_no_alignment_service_raises(self):
        """Missing alignment_service raises."""
        service = _make_service(alignment_service=None)
        with pytest.raises(Exception, match="alignment_service not available"):
            service._phase_alignment(
                _make_book(),
                "abs-123",
                "Test",
                Path("/tmp/t.epub"),
                "transcript",
                "WHISPER",
                "text",
                [],
                Mock(),
            )

    def test_alignment_failure_raises(self):
        """alignment_service.align_and_store returning False raises."""
        alignment = Mock()
        alignment.align_and_store.return_value = False
        service = _make_service(alignment_service=alignment)

        with pytest.raises(Exception, match="Alignment failed"):
            service._phase_alignment(
                _make_book(),
                "abs-123",
                "Test",
                Path("/tmp/t.epub"),
                "transcript",
                "WHISPER",
                "text",
                [],
                Mock(),
            )

    def test_success_updates_book_and_job(self, db):
        """Successful alignment updates book status and clears job error."""
        book = _save_book(db, status="processing")
        db.save_job(Job(abs_id=book.abs_id, book_id=book.id, last_attempt=time.time(), retry_count=2, last_error="prev"))
        service = _make_service(database_service=db, alignment_service=_publishing_alignment())

        service._phase_alignment(
            book, "abs-123", "Test", Path("/tmp/test.epub"), "transcript", "WHISPER", "text", [], Mock(),
        )

        current, job = db.get_book_by_id(book.id), db.get_latest_job(book.id)
        assert (current.status, current.ebook_filename) == ("active", "test.epub")
        assert (job.retry_count, job.last_error, job.progress, job.phase) == (0, None, 1.0, "Ready")

    def test_no_job_record_on_completion_does_not_crash(self, db):
        """If job record is missing at completion, it logs but does not crash."""
        book = _save_book(db, status="processing")
        service = _make_service(database_service=db, alignment_service=_publishing_alignment())

        service._phase_alignment(
            book, "abs-123", "Test", Path("/tmp/test.epub"), "transcript", "WHISPER", "text", [], Mock(),
        )

        assert db.get_book_by_id(book.id).status == "active"


def _publishing_alignment():
    def store(*_args, commit_guard, **_kwargs):
        with commit_guard():
            return True

    alignment = Mock()
    alignment.align_and_store.side_effect = store
    return alignment


# ---------------------------------------------------------------------------
# _phase_transcription (SMIL except block)
# ---------------------------------------------------------------------------


class TestPhaseTranscription:
    def test_grimmory_only_book_uses_exact_authenticated_audio_source(self):
        book = _make_book(abs_id=None, grimmory_audio_source_id="default:10:42")
        abs_client = Mock()
        grimmory_client = Mock()
        audio_files = [{"stream_url": "https://grimmory/audio", "headers": {"Authorization": "Bearer token"}}]
        grimmory_client.get_audio_files.return_value = audio_files
        ebook_parser = Mock()
        ebook_parser.extract_text_and_map.return_value = ("book text", {})
        transcriber = Mock()
        transcriber.transcribe_from_smil.return_value = None
        transcriber.process_audio.return_value = "whisper transcript"
        service = _make_service(
            abs_client=abs_client,
            grimmory_client=grimmory_client,
            ebook_parser=ebook_parser,
            transcriber=transcriber,
        )

        raw, source, _, _ = service._phase_transcription(book, None, "Test", Path("/tmp/t.epub"), None, Mock())

        assert (raw, source) == ("whisper transcript", "WHISPER")
        grimmory_client.get_audio_files.assert_called_once_with("default:10:42")
        abs_client.get_audio_files.assert_not_called()
        transcriber.process_audio.assert_called_once_with(
            f"book-{book.id}",
            audio_files,
            full_book_text="book text",
            progress_callback=transcriber.process_audio.call_args.kwargs["progress_callback"],
            phase_callback=transcriber.process_audio.call_args.kwargs["phase_callback"],
            check_current=None,
            commit_guard=nullcontext,
        )

    def test_smil_failure_falls_back_to_whisper(self):
        """SMIL extraction exception falls through to Whisper."""
        book = _make_book(storyteller_uuid=None)
        abs_client = Mock()
        abs_client.get_audio_files.return_value = ["file.mp3"]
        ebook_parser = Mock()
        ebook_parser.extract_text_and_map.return_value = ("book text", {})
        transcriber = Mock()
        transcriber.transcribe_from_smil.side_effect = RuntimeError("bad smil")
        transcriber.process_audio.return_value = "whisper transcript"

        service = _make_service(
            abs_client=abs_client,
            ebook_parser=ebook_parser,
            transcriber=transcriber,
            storyteller_client=None,
        )

        with patch.dict("os.environ", {"STORYTELLER_FORCE_MODE": "false"}):
            raw, source, text, chapters = service._phase_transcription(
                book, "abs-123", "Test", Path("/tmp/t.epub"), {"media": {"chapters": []}}, Mock()
            )

        assert source == "WHISPER"
        assert raw == "whisper transcript"


# ---------------------------------------------------------------------------
# Job control against a real database
# ---------------------------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    from src.db.database_service import DatabaseService

    service = DatabaseService(str(tmp_path / "jobs.sqlite"))
    yield service
    service.db_manager.close()


def _save_book(db, status="pending"):
    from src.db.models import Book

    return db.save_book(Book(abs_id="fixture", title="Fixture", status=status, ebook_filename="book.epub"))


def _alignment_count(db, book_id):
    from src.db.models import BookAlignment

    with db.get_session() as session:
        return session.query(BookAlignment).filter_by(book_id=book_id).count()


class TestJobControl:
    def test_cancelling_rerun_keeps_earlier_alignment(self, db):
        from src.db.models import BookAlignment

        book = _save_book(db, status="processing")
        with db.get_session() as session:
            session.add(BookAlignment(book_id=book.id, alignment_map_json='[{"char": 0, "ts": 0.0}]'))
        service = _make_service(database_service=db)

        assert service.stop_job(book.id)

        assert _alignment_count(db, book.id) == 1
        assert db.get_book_by_id(book.id).status == "active"

    def test_cancelling_first_run_marks_book_cancelled(self, db):
        book = _save_book(db, status="processing")
        service = _make_service(database_service=db)

        assert service.stop_job(book.id)

        assert db.get_book_by_id(book.id).status == "transcription_cancelled"

    def test_cancelling_running_job_discards_checkpoint(self, db):
        book = _save_book(db, status="processing")
        service = _make_service(database_service=db)
        service._running_book_id = book.id

        assert service.stop_job(book.id)

        service.transcriber.discard_audio_checkpoint.assert_called_once_with(f"book-{book.id}")

    @pytest.mark.parametrize("status", ["pending", "processing"])
    def test_failed_book_update_discards_new_job(self, db, status):
        from sqlalchemy import text

        book = _save_book(db, status=status)
        db.save_job(Job(abs_id=book.abs_id, book_id=book.id, last_attempt=1.0, phase="Earlier"))
        with db.get_session() as session:
            session.execute(text("CREATE TRIGGER fail BEFORE UPDATE ON books BEGIN SELECT RAISE(ABORT, 'locked'); END"))
        service = _make_service(database_service=db)
        service.alignment_service.has_alignment.return_value = False

        with patch("threading.Thread"):
            if status == "pending":
                with pytest.raises(Exception, match="locked"):
                    service.check_pending_jobs()
            else:
                service.cleanup_stale_jobs()

        assert db.get_latest_job(book.id).phase == "Earlier"
        assert db.get_book_by_id(book.id).status == status

    def test_failed_job_insert_leaves_book_queued(self, db):
        book = _save_book(db)
        service = _make_service(database_service=db)

        with patch.object(db, "save_job", side_effect=OSError("disk full")), pytest.raises(OSError):
            service.check_pending_jobs()

        assert db.get_book_by_id(book.id).status == "pending"
        assert service._job_thread is None

    def test_failed_job_keeps_edits_made_during_run(self, db):
        book = _save_book(db, status="processing")
        service = _make_service(database_service=db)

        def edit_then_fail(*_args, **_kwargs):
            edited = db.get_book_by_id(book.id)
            edited.title = "Edited"
            db.save_book(edited)
            raise RuntimeError("fail")

        service._phase_acquire_epub = Mock(side_effect=edit_then_fail)
        service._run_background_job(book)

        current = db.get_book_by_id(book.id)
        assert (current.title, current.status) == ("Edited", "failed_retry_later")
