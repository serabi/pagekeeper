"""Service for submitting books to Storyteller for narrated EPUB3 creation."""

import glob as glob_module
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from src.api.storyteller_readium import alignment_status, available_formats
from src.db.models import StorytellerSubmission
from src.utils.logging_utils import sanitize_exception

logger = logging.getLogger(__name__)


def force_storyteller():
    return os.getenv("STORYTELLER_ENABLED", "").lower() != "false" and (
        os.getenv("STORYTELLER_FORCE_MODE", "false").lower() == "true"
    )


class StorytellerDeferral(Exception):
    """Raised when a job should be deferred (not retried) while waiting for Storyteller processing.

    Unlike regular exceptions, this should NOT increment the retry counter —
    the book isn't failing, it's just waiting for an external process.
    """


@dataclass
class SubmissionResult:
    success: bool
    status: str = ""
    submission_dir: str = ""
    error: str = ""
    files_copied: list[str] = field(default_factory=list)


class StorytellerSubmissionService:
    """Submit a complete book via the Storyteller API or an existing watched folder."""

    def __init__(self, storyteller_client, abs_client, database_service, import_dir: str | None = None):
        self.storyteller_client = storyteller_client
        self.abs_client = abs_client
        self.database_service = database_service
        # Store the initial value but always prefer the live env var
        self._initial_import_dir = import_dir

    @property
    def import_dir(self) -> Path | None:
        """Resolve import dir from env (hot-reloadable) or initial config."""
        raw = os.environ.get("STORYTELLER_IMPORT_DIR", "").strip() or self._initial_import_dir
        return Path(raw) if raw else None

    def _api_enabled(self):
        return bool(self.storyteller_client and self.storyteller_client.is_configured())

    def is_available(self) -> bool:
        if os.getenv("STORYTELLER_ENABLED", "").lower() == "false":
            return False
        folder = self.import_dir
        if not folder:
            return self._api_enabled()
        return folder.is_dir() and os.access(folder, os.W_OK)

    def submit_book(
        self, abs_id: str, title: str, ebook_path: Path, audio_files: list[dict], *, submission_id=None
    ) -> SubmissionResult:
        """Stage every track before exposing the book to Storyteller."""
        if not self.is_available():
            return SubmissionResult(False, error="Storyteller API or import directory not configured or not writable")
        if not ebook_path or not ebook_path.is_file():
            return SubmissionResult(False, error="Ebook file not found")
        if not audio_files:
            return SubmissionResult(False, error="Audio files are required for Storyteller submission")

        book = self.database_service.get_book_by_abs_id(abs_id)
        if not book:
            return SubmissionResult(False, error="No PageKeeper book found")
        submission = self.database_service.get_active_storyteller_submission_by_book_id(book.id)
        if submission_id is not None and (not submission or submission.id != submission_id):
            return SubmissionResult(False, error="Storyteller submission cancelled")
        folder = self.import_dir
        name = self._sanitize_dirname(title, abs_id)
        if not name or Path(name).name != name or name in (".", ".."):
            return SubmissionResult(False, error="Invalid submission directory name")
        try:
            if folder:
                target = folder / name
                if target.exists() or target.is_symlink():
                    return SubmissionResult(False, error="The Storyteller import folder already contains this title")
                if self._api_enabled() and self.storyteller_client.find_imports(title):
                    return SubmissionResult(False, error="Link the existing Storyteller book with this title")

            with TemporaryDirectory(prefix=".pagekeeper-", dir=folder) as tmp:
                stage = Path(tmp) / name
                stage.mkdir()
                files = [ebook_path]
                for index, audio in enumerate(audio_files, 1):
                    ext = (audio.get("ext") or "mp3").lstrip(".")
                    if not re.fullmatch(r"[a-zA-Z0-9]+", ext) or not audio.get("stream_url"):
                        return SubmissionResult(False, error="Invalid audio file")
                    stem = name if len(audio_files) == 1 else f"{name}_{index:02d}"
                    path = self._download_file(audio["stream_url"], stage / f"{stem}.{ext}")
                    if not path:
                        return SubmissionResult(False, error="Failed to download all audio files")
                    files.append(path)

                if submission:
                    active = self.database_service.get_active_storyteller_submission_by_book_id(book.id)
                    if not active or active.id != submission.id:
                        return SubmissionResult(False, error="Storyteller submission cancelled")
                if folder:
                    shutil.copy2(ebook_path, stage / ebook_path.name)
                    stage.rename(target)
                    uuid = self._wait_for_import(title) if self._api_enabled() else None
                else:
                    uuid = self.storyteller_client.upload_book(files)

            if not submission:
                submission = StorytellerSubmission(abs_id=abs_id, book_id=book.id, status="queued")
                self.database_service.save_storyteller_submission(submission)
            submission.storyteller_uuid = uuid
            submission.submission_dir = name if folder else None
            status = "queued"
            if uuid:
                details = self.storyteller_client.get_book_details(uuid)
                if details:
                    status = self._start_or_observe(details, submission.status)
            if not self._update_submission_status(submission, status):
                return SubmissionResult(False, error="Storyteller submission cancelled")
            return SubmissionResult(
                status != "failed",
                status=status,
                submission_dir=submission.submission_dir or "",
                files_copied=[path.name for path in files],
                error="Storyteller could not start processing" if status == "failed" else "",
            )
        except Exception as exc:
            logger.warning("Storyteller submission failed for book %s: %s", book.id, sanitize_exception(exc))
            return SubmissionResult(False, error="Storyteller submission failed. Check the server and permissions.")

    def _find_staged_import(self, title):
        try:
            return self.storyteller_client.find_imports(title)
        except (ConnectionError, RuntimeError) as exc:
            # The folder has already been published. Keep tracking it through a server outage.
            logger.warning("Waiting for the Storyteller import: %s", exc)
            return []

    def _wait_for_import(self, title):
        timeout = int(os.environ.get("STORYTELLER_IMPORT_DETECT_TIMEOUT", "120"))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            matches = self._find_staged_import(title)
            if len(matches) == 1:
                return matches[0]["uuid"]
            if len(matches) > 1:
                break
            time.sleep(min(10, max(0, deadline - time.monotonic())))
        return None

    def _start_or_observe(self, details, current):
        """Never restart an in-progress or finished alignment on a poll."""
        status = alignment_status(details)
        if status:
            return status
        if current == "processing":
            return current
        if not {"ebook", "audiobook"}.issubset(available_formats(details)):
            return "queued"
        return "processing" if self.storyteller_client.trigger_processing(details["uuid"]) else "failed"

    def track_linked_book(self, book, details):
        """Give externally started jobs the same deadline as a PageKeeper upload."""
        status = self._start_or_observe(details, "queued")
        if status != "processing":
            return False
        self.database_service.save_storyteller_submission(
            StorytellerSubmission(
                abs_id=book.abs_id,
                book_id=book.id,
                storyteller_uuid=book.storyteller_uuid,
                status=status,
            )
        )
        return True

    def check_status(self, abs_id: str) -> str:
        book = self.database_service.get_book_by_abs_id(abs_id)
        submission = self.database_service.get_storyteller_submission_by_book_id(book.id) if book else None
        if not submission:
            return "not_found"
        if submission.status not in ("queued", "processing"):
            return submission.status

        if submission.submitted_at:
            start = submission.submitted_at
            if start.tzinfo is None:
                start = start.replace(tzinfo=UTC)
            if (datetime.now(UTC) - start).total_seconds() > 3600 * int(os.getenv("STORYTELLER_MAX_WAIT_HOURS", "12")):
                self._update_submission_status(submission, "failed")
                return "failed"

        submission.storyteller_uuid = submission.storyteller_uuid or book.storyteller_uuid
        if self._api_enabled():
            if not submission.storyteller_uuid:
                # An empty reservation belongs to the worker still transferring the files.
                if not submission.submission_dir:
                    return submission.status
                matches = self._find_staged_import(book.title)
                if len(matches) != 1:
                    return submission.status
                submission.storyteller_uuid = matches[0]["uuid"]
            details = self.storyteller_client.get_book_details(submission.storyteller_uuid)
            if not details:
                return submission.status
            status = self._start_or_observe(details, submission.status)
            if status == "queued" and book.storyteller_uuid:
                # A linked edition is already imported. Waiting will not supply a missing format.
                status = "failed"
        else:
            status = "ready" if self._legacy_ready(submission, book.title) else "processing"
        self._update_submission_status(submission, status)
        return status

    def _legacy_ready(self, submission, title):
        assets_dir = os.environ.get("STORYTELLER_ASSETS_DIR", "").strip()
        if not assets_dir:
            return False
        if submission.storyteller_uuid and self.storyteller_client:
            if self.storyteller_client.get_word_timeline_chapters(submission.storyteller_uuid, title_hint=title):
                return True
        if not submission.submission_dir:
            return False
        root = (Path(assets_dir) / "assets").resolve()
        escaped = glob_module.escape(submission.submission_dir)
        return any(
            path.is_dir() and root in path.resolve().parents and any(path.iterdir())
            for path in root.glob(f"{escaped}*/transcriptions")
        )

    def _update_submission_status(self, submission, new_status: str):
        return self.database_service.update_storyteller_submission_status(
            submission.id,
            new_status,
            datetime.now(UTC),
            storyteller_uuid=submission.storyteller_uuid,
            submission_dir=submission.submission_dir,
        )

    def _sanitize_dirname(self, title: str, abs_id: str) -> str:
        """Create a safe, deterministic directory name from a book title."""
        clean = re.sub(r'[<>:"/\\|?*]', "", title)
        clean = clean.strip(". ")
        if not clean:
            clean = re.sub(r"[^a-zA-Z0-9_-]", "", abs_id)
        if len(clean) > 200:
            clean = clean[:200]
        return clean

    def _download_file(self, url: str, dest: Path) -> Path | None:
        """Download a file from a URL to a local path.

        After download, checks if the file's actual format matches the extension.
        ABS sometimes reports .mp3 for files that are actually M4A/M4B (AAC in MP4
        container). Storyteller's ffmpeg fails on the mismatch, so we fix it here.

        Returns the final Path (possibly renamed) on success, None on failure.
        """
        try:
            with requests.get(url, stream=True, timeout=300) as r:
                r.raise_for_status()
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(chunk_size=8192):
                        f.write(chunk)

            # Detect actual format from file magic bytes
            corrected = self._fix_audio_extension(dest)
            logger.debug(f"Downloaded: {corrected.name}")
            return corrected
        except Exception as e:
            logger.error("Storyteller audio download failed (%s)", type(e).__name__)
            return None

    @staticmethod
    def _fix_audio_extension(filepath: Path) -> Path:
        """Rename audio file if its extension doesn't match its actual container format."""
        try:
            with open(filepath, "rb") as f:
                header = f.read(12)
        except OSError:
            return filepath

        # MP4/M4A/M4B: bytes 4-8 are 'ftyp'
        if len(header) >= 8 and header[4:8] == b"ftyp":
            current_ext = filepath.suffix.lower()
            if current_ext in (".mp3", ".ogg", ".flac", ".wav"):
                new_path = filepath.with_suffix(".m4b")
                filepath.rename(new_path)
                logger.info(f"Storyteller: renamed {filepath.name} -> {new_path.name} (actual format is MP4/M4A)")
                return new_path

        return filepath
