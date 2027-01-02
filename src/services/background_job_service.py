import logging
import os
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

from src.api.storyteller_readium import alignment_status
from src.db.models import Book, BookAlignment, Job, StorytellerSubmission
from src.services.storyteller_submission_service import StorytellerDeferral, force_storyteller
from src.sync_clients.abs_sync_client import TRANSCRIPT_DB_MANAGED
from src.utils.epub_resolver import get_local_epub
from src.utils.logging_utils import sanitize_exception, sanitize_log_data
from src.utils.managed_epub import managed_digest
from src.utils.transcriber import TranscriptionInterrupted

logger = logging.getLogger(__name__)
_WAITING_FOR_STORYTELLER = "Awaiting Storyteller"


class JobStopped(Exception):
    pass


class BackgroundJobService:
    """Handles background transcription/alignment jobs for books."""

    shutdown_requested = threading.Event()

    def __init__(
        self,
        database_service,
        abs_client,
        grimmory_client,
        ebook_parser,
        transcriber,
        alignment_service,
        library_service,
        storyteller_client,
        storyteller_submission_service,
        epub_cache_dir,
        data_dir,
        books_dir,
    ):
        self.database_service = database_service
        self.abs_client = abs_client
        self.grimmory_client = grimmory_client
        self.ebook_parser = ebook_parser
        self.transcriber = transcriber
        self.alignment_service = alignment_service
        self.library_service = library_service
        self.storyteller_client = storyteller_client
        self.storyteller_submission_service = storyteller_submission_service
        self.epub_cache_dir = epub_cache_dir
        self.data_dir = data_dir
        self.books_dir = books_dir

        self._job_thread = None
        self._job_lock = threading.RLock()
        self._running_book_id = None

    def prune_hardcover_sync_logs(self):
        """Delete Hardcover sync log entries older than the configured retention period."""
        try:
            retention_days = int(os.getenv("HARDCOVER_LOG_RETENTION_DAYS", 90))
            cutoff = datetime.now(UTC) - timedelta(days=retention_days)
            deleted = self.database_service.prune_hardcover_sync_logs(cutoff)
            if deleted:
                logger.info(f"Pruned {deleted} Hardcover sync log entries older than {retention_days} days")
        except Exception as e:
            logger.warning(f"Could not prune Hardcover sync logs: {e}")

    def cleanup_stale_jobs(self):
        """Reset jobs that were interrupted mid-process on restart."""
        try:
            # Get books with crashed status and reset them to active
            crashed_books = self.database_service.get_books_by_status("crashed")
            for book in crashed_books:
                book.status = "active"
                self.database_service.save_book(book)
                logger.info(f"Reset crashed book status: {sanitize_log_data(book.title)}")

            # Check stale books — recover if alignment exists, else handle per-status
            candidates = (
                self.database_service.get_books_by_status("processing")
                + self.database_service.get_books_by_status("failed_retry_later")
                + self.database_service.get_books_by_status("pending")
                + self.database_service.get_books_by_status("failed_permanent")
            )

            for book in candidates:
                has_alignment = False
                if self.alignment_service:
                    has_alignment = self.alignment_service.has_alignment(book.id)

                if has_alignment:
                    # A previous alignment does not complete a new Storyteller request.
                    submission = self.database_service.get_storyteller_submission_by_book_id(book.id)
                    if (submission and submission.status in ("queued", "processing")) or (
                        book.status == "pending" and getattr(book, "storyteller_uuid", None)
                    ):
                        has_alignment = False

                if has_alignment:
                    if book.status != "active":
                        logger.info(
                            f"Found orphan alignment for '{book.status}' book: {sanitize_log_data(book.title)} — Marking ACTIVE"
                        )
                        book.status = "active"
                        self.database_service.save_book(book)
                elif book.status == "processing":
                    logger.info(f"Recovering interrupted job: {sanitize_log_data(book.title)}")
                    existing_job = self.database_service.get_latest_job(book.id)
                    job = Job(
                        abs_id=book.abs_id,
                        book_id=book.id,
                        last_attempt=time.time(),
                        retry_count=existing_job.retry_count if existing_job else 0,
                        last_error="Interrupted by restart. Retry to continue from the last completed audio chunk.",
                        phase="Restarted",
                    )
                    self.database_service.save_job(job, book_status="failed_retry_later")

        except Exception as e:
            logger.error(f"Error cleaning up stale jobs: {e}")

    def check_pending_jobs(self):
        """
        Check for pending jobs and run them in a BACKGROUND thread
        so we don't block the sync cycle.
        """
        with self._job_lock:
            if self._job_thread and self._job_thread.is_alive():
                return

            target_book = None
            eligible_books = []
            max_retries = int(os.getenv("JOB_MAX_RETRIES", 5))
            retry_delay_mins = int(os.getenv("JOB_RETRY_DELAY_MINS", 15))

            pending_books = self.database_service.get_books_by_status("pending")
            for book in pending_books:
                eligible_books.append(book)
                if not target_book:
                    target_book = book

            if not target_book:
                failed_books = self.database_service.get_books_by_status("failed_retry_later")
                oldest_attempt = float("inf")
                for book in failed_books:
                    job = self.database_service.get_latest_job(book.id)
                    if job:
                        retry_count = job.retry_count or 0
                        last_attempt = job.last_attempt or 0

                        waiting = getattr(job, "phase", None) == _WAITING_FOR_STORYTELLER
                        if not waiting and (
                            retry_count >= max_retries or time.time() - last_attempt <= retry_delay_mins * 60
                        ):
                            continue

                        # Poll deferred alignments on the regular job tick. Rotate across waiting books.
                        eligible_books.append(book)
                        if last_attempt < oldest_attempt:
                            target_book = book
                            oldest_attempt = last_attempt

            if not target_book:
                return

            total_jobs = len(eligible_books)
            job_idx = (eligible_books.index(target_book) + 1) if total_jobs else 1

            logger.info(
                f"[{job_idx}/{total_jobs}] Starting background transcription: {sanitize_log_data(target_book.title)}"
            )

            # Create or update job record, preserving existing retry_count
            existing_job = self.database_service.get_latest_job(target_book.id)
            job = Job(
                abs_id=target_book.abs_id,
                book_id=target_book.id,
                last_attempt=time.time(),
                retry_count=existing_job.retry_count if existing_job else 0,
                last_error=None,
                progress=0.0,
                phase="Preparing ebook",
            )
            attempt = self.database_service.save_job(job, book_status="processing")
            target_book.status = "processing"
            self._running_book_id = target_book.id

            self._job_thread = threading.Thread(
                target=self._run_background_job, args=(target_book, job_idx, total_jobs, attempt), daemon=True
            )
            self._job_thread.start()

    def stop_job(self, book_id, *, deleting=False):
        with self._job_lock:
            book = self.database_service.get_book_by_id(book_id)
            if book is None:
                return False
            if deleting:
                self.transcriber.forget_transcript(f"book-{book_id}")
                self.database_service.delete_book(book_id)
            elif book.status in ("pending", "processing", "failed_retry_later", "failed_permanent"):
                with self.database_service.get_session() as session:
                    has_alignment = session.query(BookAlignment.id).filter_by(book_id=book_id).first() is not None
                    status = "active" if has_alignment else "transcription_cancelled"
                    session.query(Book).filter_by(id=book_id).update({"status": status})
            else:
                return False
            self.transcriber.discard_audio_checkpoint(f"book-{book_id}")
            return True

    def retry_job(self, book_id):
        with self._job_lock:
            book = self.database_service.get_book_by_id(book_id)
            if book is None or book.status not in ("failed_retry_later", "failed_permanent", "transcription_cancelled"):
                return False
            if self._running_book_id == book_id:
                return False
            self.database_service.delete_jobs_for_book(book_id)
            submission = self.database_service.get_storyteller_submission_by_book_id(book_id)
            if submission and submission.status == "failed" and force_storyteller():
                # Retry a known upload in place. Start a fresh transfer only if nothing was imported.
                if submission.storyteller_uuid or submission.submission_dir:
                    self.database_service.save_storyteller_submission(
                        StorytellerSubmission(
                            abs_id=book.abs_id,
                            book_id=book.id,
                            storyteller_uuid=submission.storyteller_uuid,
                            submission_dir=submission.submission_dir,
                        )
                    )
                else:
                    with self.database_service.get_session() as session:
                        session.query(StorytellerSubmission).filter_by(id=submission.id, status="failed").update(
                            {"status": "superseded"}
                        )
            book.status = "pending"
            self.database_service.save_book(book)
            return True

    @contextmanager
    def _current_attempt(self, book_id, attempt):
        with self._job_lock:
            if self.shutdown_requested.is_set():
                raise JobStopped()
            if attempt is not None:
                book = self.database_service.get_book_by_id(book_id)
                job = self.database_service.get_latest_job(book_id)
                if book is None or book.status != "processing" or job is None or job.id != attempt.id:
                    raise JobStopped()
            yield

    def _run_background_job(self, book, job_idx=1, job_total=1, attempt=None):
        abs_id = book.abs_id
        book_title = book.title or "Unknown"
        max_retries = int(os.getenv("JOB_MAX_RETRIES", 5))
        cache_key = f"book-{book.id}"

        def commit_guard():
            return self._current_attempt(book.id, attempt)

        def check_current():
            with commit_guard():
                pass

        def update_progress(local_pct, phase, description=None):
            phase_map = {1: (0.0, 0.1), 2: (0.1, 0.8), 3: (0.9, 0.1)}
            base, span = phase_map[phase]
            changes = {"progress": None if local_pct is None else base + local_pct * span}
            if description:
                changes["phase"] = description
            with commit_guard():
                self.database_service.update_latest_job(book.id, **changes)

        logger.info(f"[{job_idx}/{job_total}] Processing '{sanitize_log_data(book_title)}'")
        try:
            epub_path, item_details = self._phase_acquire_epub(book, update_progress, commit_guard=commit_guard)
            update_progress(None, 2, "Preparing audiobook")
            raw_transcript, transcript_source, book_text, chapters = self._phase_transcription(
                book, abs_id, book_title, epub_path, item_details, update_progress,
                check_current=check_current, commit_guard=commit_guard,
            )
            update_progress(None, 3, "Aligning audiobook and ebook")
            self._phase_alignment(
                book, abs_id, book_title, epub_path, raw_transcript, transcript_source, book_text, chapters,
                update_progress, commit_guard=commit_guard,
            )
            with self._job_lock:
                if transcript_source == "WHISPER":
                    self.transcriber.remember_transcript(cache_key)
                self.transcriber.discard_audio_checkpoint(cache_key)
        except JobStopped:
            pass
        except Exception as exc:
            logger.warning("Processing interrupted for book %s (%s)", book.id, sanitize_exception(exc))
            deferred = isinstance(exc, StorytellerDeferral)
            try:
                with commit_guard():
                    job = self.database_service.get_latest_job(book.id)
                    retry_count = ((job.retry_count or 0) if job else 0) + (0 if deferred else 1)
                    error = (
                        str(exc)
                        if deferred or isinstance(exc, TranscriptionInterrupted)
                        else ("PageKeeper could not prepare or align this book. Check the sources and retry.")
                    )
                    status = "failed_permanent" if not deferred and retry_count >= max_retries else "failed_retry_later"
                    # Touch only the status so edits made to the book during the run survive.
                    with self.database_service.get_session() as session:
                        session.add(
                            Job(
                                abs_id=abs_id,
                                book_id=book.id,
                                last_attempt=time.time(),
                                retry_count=retry_count,
                                last_error=error,
                                progress=job.progress if job else 0.0,
                                phase=_WAITING_FOR_STORYTELLER if deferred else "Interrupted",
                            )
                        )
                        session.query(Book).filter_by(id=book.id).update({"status": status})
            except JobStopped:
                pass
        finally:
            with self._job_lock:
                if attempt is not None:
                    self._running_book_id = None
                    current = self.database_service.get_book_by_id(book.id)
                    if current is None or current.status in ("transcription_cancelled", "active"):
                        self.transcriber.discard_audio_checkpoint(cache_key)

    def _phase_acquire_epub(self, book, update_progress, commit_guard=nullcontext):
        """Phase 1 (0-10%): Locate or download the EPUB file."""
        abs_id = book.abs_id
        ebook_filename = book.ebook_filename
        update_progress(0.0, 1)

        item_details = self.abs_client.get_item_details(abs_id)

        epub_path = None
        if self.library_service and item_details and not managed_digest(ebook_filename):
            try:
                epub_path = self.library_service.acquire_ebook(item_details)
            except Exception as e:
                logger.warning(
                    f"Failed to acquire ebook from library service for '{sanitize_log_data(ebook_filename)}': {e}"
                )

        if not epub_path:
            epub_path = get_local_epub(ebook_filename, self.books_dir, self.epub_cache_dir, self.grimmory_client)

        update_progress(1.0, 1)
        if not epub_path:
            raise FileNotFoundError(f"Could not locate or download: {ebook_filename}")

        epub_path = Path(epub_path)

        # Lock KOSync hash from original EPUB before any Storyteller modifications
        try:
            if not book.kosync_doc_id:
                logger.info(f"Locking KOSync ID from original EPUB: {epub_path.name}")
                computed_hash = self.ebook_parser.get_kosync_id(epub_path)
                if computed_hash:
                    book.kosync_doc_id = computed_hash
                    if not book.original_ebook_filename:
                        book.original_ebook_filename = book.ebook_filename
                    from src.services.kosync_service import ensure_kosync_document

                    with commit_guard():
                        self.database_service.save_book(book)
                        ensure_kosync_document(book, self.database_service)
                    logger.info(f"Locked KOSync ID: {computed_hash}")
        except JobStopped:
            raise
        except Exception as e:
            logger.warning(f"Failed to eager-lock KOSync ID: {e}")

        return epub_path, item_details

    def _phase_transcription(self, book, abs_id, book_title, epub_path, item_details, update_progress,
                             check_current=None, commit_guard=nullcontext):
        """Phase 2 (10-90%): Generate transcript via Storyteller, SMIL, or Whisper."""
        raw_transcript = None
        transcript_source = None

        chapters = item_details.get("media", {}).get("chapters", []) if item_details else []
        book_text, _ = self.ebook_parser.extract_text_and_map(epub_path)

        media = (item_details or {}).get("media", {})
        duration = media.get("duration") or (chapters[-1].get("end") if chapters else None)
        storyteller = self._try_storyteller_alignment(
            book, abs_id, book_text, duration, update_progress, commit_guard=commit_guard
        )
        if storyteller:
            raw_transcript, transcript_source = storyteller
            return raw_transcript, transcript_source, book_text, chapters

        if force_storyteller():
            if (
                not book.storyteller_uuid
                and abs_id
                and self._auto_submit_to_storyteller(book, abs_id, book_title, epub_path)
            ):
                raise StorytellerDeferral("Waiting for Storyteller to align the submitted book.")
            raise TranscriptionInterrupted(
                "Storyteller alignment unavailable. Check the linked edition and its processing status, then retry."
            )

        # Priority 2: SMIL extraction
        if not transcript_source and hasattr(self.transcriber, "transcribe_from_smil"):
            try:
                raw_transcript = self.transcriber.transcribe_from_smil(
                    abs_id,
                    epub_path,
                    chapters,
                    full_book_text=book_text,
                    progress_callback=lambda p: update_progress(p, 2),
                )
            except JobStopped:
                raise
            except Exception as e:
                raw_transcript = None
                transcript_source = None
                logger.warning(f"SMIL extraction failed for '{book.title}': {e}")
            if raw_transcript:
                transcript_source = "SMIL"

        # Priority 3: Whisper transcription
        if not raw_transcript:
            logger.info("SMIL extraction skipped/failed, falling back to Whisper transcription")
            audio_source_id = getattr(book, "grimmory_audio_source_id", None)
            if abs_id:
                audio_files = self.abs_client.get_audio_files(abs_id)
            elif audio_source_id:
                audio_files = self.grimmory_client.get_audio_files(audio_source_id)
            else:
                audio_files = []
            raw_transcript = self.transcriber.process_audio(
                f"book-{book.id}",
                audio_files,
                full_book_text=book_text,
                progress_callback=lambda p: update_progress(p, 2),
                phase_callback=lambda phase, pct: update_progress(pct, 2, phase),
                check_current=check_current,
                commit_guard=commit_guard,
            )
            if raw_transcript:
                transcript_source = "WHISPER"
        elif transcript_source == "SMIL":
            update_progress(1.0, 2)

        return raw_transcript, transcript_source, book_text, chapters

    def _phase_alignment(
        self,
        book,
        abs_id,
        book_title,
        epub_path,
        raw_transcript,
        transcript_source,
        book_text,
        chapters,
        update_progress,
        commit_guard=nullcontext,
    ):
        """Phase 3 (90-100%): Align transcript to book text and finalize."""

        @contextmanager
        def publish():
            # The map and the finished book commit together, so cancel sees either the old run or the new one.
            with commit_guard(), self.database_service.get_session() as session:
                yield session
                session.query(Book).filter_by(id=book.id).update(
                    {"transcript_file": TRANSCRIPT_DB_MANAGED, "ebook_filename": epub_path.name, "status": "active"}
                )
                job = session.query(Job).filter_by(book_id=book.id).order_by(Job.last_attempt.desc()).first()
                if job is not None:
                    job.retry_count, job.last_error, job.progress, job.phase = 0, None, 1.0, "Ready"

        if transcript_source == "STORYTELLER_NATIVE":
            update_progress(None, 3)
            with publish() as session:
                self.alignment_service._save_alignment(book.id, raw_transcript, source="storyteller", session=session)
        else:
            if not raw_transcript:
                raise Exception("Failed to generate transcript from both SMIL and Whisper.")
            if not self.alignment_service:
                raise Exception("Cannot align transcript: alignment_service not available")

            logger.info(f"Aligning transcript ({transcript_source}) using Anchored Alignment...")
            update_progress(None, 3)
            if not self.alignment_service.align_and_store(
                book.id, raw_transcript, book_text, chapters, source=transcript_source.lower(), commit_guard=publish
            ):
                raise Exception("Alignment failed to generate valid map.")

        logger.info(f"Completed: {sanitize_log_data(book_title)}")

    def _try_storyteller_alignment(self, book, abs_id, book_text, duration, update_progress, commit_guard=nullcontext):
        """Return raw Readium segments or a prebuilt legacy word-timeline map."""
        client = self.storyteller_client
        submissions = self.storyteller_submission_service
        force = force_storyteller()
        if not client or os.getenv("STORYTELLER_ENABLED", "").lower() == "false":
            return None

        submission = None
        if submissions and abs_id:
            submission = self.database_service.get_storyteller_submission_by_book_id(book.id)
            if submission and submission.status in ("queued", "processing"):
                status = submissions.check_status(abs_id)
                if status in ("queued", "processing"):
                    raise StorytellerDeferral("Waiting for Storyteller to finish processing.")
                submission = self.database_service.get_storyteller_submission_by_book_id(book.id)
            if (
                submission
                and submission.status == "ready"
                and submission.storyteller_uuid
                and not book.storyteller_uuid
            ):
                with commit_guard():
                    uuid = self.database_service.attach_ready_storyteller_submission(book.id, submission.id)
                    if not uuid:
                        raise JobStopped()
                    book.storyteller_uuid = uuid
            if submission and submission.status == "failed" and force and not book.storyteller_uuid:
                raise TranscriptionInterrupted(
                    "Storyteller submission failed or timed out. Check the import and link the book, then retry."
                )

        legacy_folder = submission.submission_dir if submission and submission.status == "ready" else None
        if not book.storyteller_uuid and not legacy_folder:
            return None

        try:
            details = (
                client.get_book_details(book.storyteller_uuid)
                if book.storyteller_uuid and client.is_configured()
                else None
            )
            if isinstance(details, dict):
                status = alignment_status(details)
                native = client.supports_v3()
                if status == "ready" and native:
                    segments = client.get_readaloud_transcript(
                        details, lambda pct: update_progress(pct, 2, "Reading Storyteller timing")
                    )
                    expected = duration or details["readaloud"].get("duration")
                    if not segments or (expected and not 0.85 <= segments[-1]["end"] / float(expected) <= 1.15):
                        raise ValueError("Storyteller duration does not match the audiobook")
                    if not self.transcriber.validate_smil(segments, book_text)[0]:
                        raise ValueError("Storyteller text does not match the ebook")
                    return segments, "STORYTELLER"

                if (
                    submission
                    and submission.status == "failed"
                    and submission.storyteller_uuid == book.storyteller_uuid
                ):
                    return None
                if status == "processing" or (force and status is None):
                    if submissions and abs_id and submissions.track_linked_book(book, details):
                        raise StorytellerDeferral("Waiting for Storyteller to align the linked book.")
                if native:
                    return None

            if os.environ.get("STORYTELLER_ASSETS_DIR", "").strip():
                chapters = (
                    client.get_word_timeline_chapters(book.storyteller_uuid)
                    if book.storyteller_uuid
                    else client.get_word_timeline_chapters(None, title_hint=legacy_folder)
                )
                if chapters:
                    mapping = self._do_storyteller_alignment(book, abs_id, chapters, book_text, update_progress)
                    if mapping:
                        return mapping, "STORYTELLER_NATIVE"
        except (JobStopped, StorytellerDeferral):
            raise
        except Exception as exc:
            logger.warning("Could not use Storyteller timing for book %s: %s", book.id, sanitize_exception(exc))
        return None

    def _do_storyteller_alignment(self, book, abs_id, st_chapters, book_text, update_progress) -> list[dict] | None:
        """Build the Storyteller alignment map once chapters are available; phase 3 publishes it."""
        if not self.alignment_service:
            logger.warning(
                f"Skipping Storyteller alignment for '{sanitize_log_data(book.title)}': alignment_service not available"
            )
            return None
        logger.info(
            f"Using Storyteller wordTimeline for '{sanitize_log_data(book.title)}' ({len(st_chapters)} chapters)"
        )
        update_progress(0.5, 2)
        alignment_map = self.alignment_service.build_storyteller_alignment(book.id, st_chapters, book_text)
        if alignment_map:
            update_progress(1.0, 2)
        return alignment_map

    def _auto_submit_to_storyteller(self, book, abs_id, book_title, epub_path) -> bool:
        """Auto-submit a book to Storyteller when force mode is on.

        Returns True if submission was successful and the job should defer.
        """
        if not self.storyteller_submission_service or not self.storyteller_submission_service.is_available():
            logger.warning(
                f"Cannot auto-submit '{sanitize_log_data(book_title)}' to Storyteller: "
                "check Storyteller credentials and the optional import directory"
            )
            return False

        audio_files = self.abs_client.get_audio_files(abs_id)
        if not audio_files:
            logger.warning(f"Cannot auto-submit '{sanitize_log_data(book_title)}' to Storyteller: no audio files found")
            return False

        logger.info(f"Auto-submitting '{sanitize_log_data(book_title)}' to Storyteller (force mode)")
        submission = self.database_service.save_storyteller_submission(
            StorytellerSubmission(abs_id=abs_id, book_id=book.id)
        )
        result = self.storyteller_submission_service.submit_book(
            abs_id=abs_id, title=book_title, ebook_path=epub_path, audio_files=audio_files, submission_id=submission.id
        )
        if result.success:
            logger.info(
                f"Auto-submitted '{sanitize_log_data(book_title)}' to Storyteller: "
                f"{len(result.files_copied)} files copied"
            )
            return True
        else:
            self.database_service.update_storyteller_submission_status(submission.id, "failed")
            logger.error(f"Auto-submission to Storyteller failed for '{sanitize_log_data(book_title)}': {result.error}")
            return False
