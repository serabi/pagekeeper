"""Track explicitly linked BookFusion editions and hand off to paired audiobooks."""

import logging
import math
import time

from src.api.bookfusion_reader import ReaderError
from src.db.models import State
from src.services.status_machine import StatusMachine
from src.services.write_tracker import record_write
from src.utils.bookfusion_position import has_page_position, reading_offset, reading_position, verified_epub
from src.utils.runtime_config import get_float

logger = logging.getLogger(__name__)


def _same_passage(previous, position, percentage, index, text, spine):
    # BookFusion may recalculate percentages when a reader reopens the same text.
    cfi = position.get("cfi")
    if previous.cfi and (cfi or has_page_position(position)):
        return cfi == previous.cfi or reading_offset({"cfi": previous.cfi}, text, spine) == index
    return cfi == previous.cfi and previous.percentage == percentage


def _aligned_progress(book, timestamp, index, text):
    return min(1.0, timestamp / book.duration) if book.duration else index / len(text)


class BookFusionProgressService:
    def __init__(self, reader, abs_client, database_service, ebook_parser, alignment_service):
        self.reader = reader
        self.audio = abs_client
        self.db = database_service
        self.parser = ebook_parser
        self.alignment = alignment_service

    def sync_linked(self, target_book_id, pending, container):
        audio_updates, changed_ebooks = {}, set()
        if not self.reader.is_configured():
            return audio_updates, changed_ebooks

        for link in self.db.get_bookfusion_progress_candidates(target_book_id):
            if link.book_id in pending:
                continue
            try:
                saved = self._handoff(link, container)
                if saved is not None:
                    if link.abs_id is None:
                        changed_ebooks.add(link.book_id)
                    else:
                        audio_updates[link.abs_id] = {"currentTime": saved.timestamp}
                self.db.set_bookfusion_progress_error(link, None)
            except ReaderError as error:
                logger.warning("BookFusion book %s: %s", link.book_id, error)
                self.db.set_bookfusion_progress_error(link, str(error))
            except Exception:
                logger.exception("BookFusion handoff failed for book %s", link.book_id)
                self.db.set_bookfusion_progress_error(link, "Could not sync this book. Check the EPUB and alignment.")
        return audio_updates, changed_ebooks

    def _book(self, link):
        book = self.db.get_book_by_id(link.book_id)
        if not link.matches(book):
            raise ReaderError("The paired files changed. Unlink this edition and select the correct EPUB.")
        if book.status not in ("active", "not_started"):
            raise ReaderError("Resume reading to sync this book.")
        return book

    def _audio_position(self, book):
        data = self.audio.get_progress(book.abs_id, verify_unstarted=True)
        timestamp = data.get("currentTime") if isinstance(data, dict) else None
        if type(timestamp) not in (int, float) or not math.isfinite(timestamp) or timestamp < 0:
            raise ReaderError("Could not verify the Audiobookshelf position.")
        if data.get("isFinished"):
            raise ReaderError("This audiobook is marked finished in Audiobookshelf.")
        return timestamp

    def _active_book(self, link):
        """Recheck the link under the account lock after reading the remote position."""
        active = self.db.get_bookfusion_progress_link(link.book_id)
        if (
            not active
            or active.user_book_id != link.user_book_id
            or active.ebook_sha256 != link.ebook_sha256
            or not self.reader.is_configured()
        ):
            return None
        return self._book(link)

    def _track_ebook(self, link, position, index, text, spine):
        percentage = float(position["percentage"]) / 100
        with self.reader.lock:
            book = self._active_book(link)
            if not book:
                return
            previous = self.db.get_state(book.id, "bookfusion")
            if previous and (
                previous.percentage > percentage or _same_passage(previous, position, percentage, index, text, spine)
            ):
                return
            verified_epub(self.parser, book, link.ebook_sha256)
            if book.status == "not_started":
                result = StatusMachine(self.db).promote_not_started(book, percentage, source_label="BookFusion")
                if not result or not result.get("success"):
                    return
            return self._save_position(book, position, percentage)

    def _save_position(self, book, position, percentage, audio_time=None):
        return self.db.save_state(
            State(
                book_id=book.id,
                abs_id=book.abs_id,
                client_name="bookfusion",
                last_updated=time.time(),
                percentage=percentage,
                cfi=position.get("cfi"),
                timestamp=audio_time,
            )
        )

    def _handoff(self, link, container):
        book = self._book(link)
        if book.sync_mode == "audiobook":
            if not self.audio.is_configured():
                raise ReaderError("Connect Audiobookshelf in Settings to sync progress.")
            if not self.alignment.has_alignment(book.id):
                raise ReaderError("Finish aligning the audiobook and EPUB to start syncing.")
        path, digest = verified_epub(self.parser, book, link.ebook_sha256)
        text, spine = self.parser.extract_text_and_map(path, content_digest=digest)
        if not text or not spine:
            raise ReaderError("Could not read text from the paired EPUB.")
        position = self.reader.get_position(link.user_book_id)
        index = reading_offset(position, text, spine)
        if book.sync_mode == "ebook_only":
            return self._track_ebook(link, position, index, text, spine)

        ebook_time = self.alignment.get_time_for_text(book.id, char_offset_hint=index) if index else 0
        current_time = self._audio_position(book)
        if ebook_time is None or book.duration and max(current_time, ebook_time) > book.duration + 1:
            raise ReaderError("This position is outside the available audio alignment.")
        # Completion and the dashboard must use the passage that drove the handoff.
        if position.get("cfi") or has_page_position(position):
            percentage = _aligned_progress(book, ebook_time, index, text)
        else:
            percentage = float(position["percentage"]) / 100
        previous = self.db.get_state(book.id, "bookfusion")
        if (
            previous
            and previous.timestamp is not None
            and abs(previous.timestamp - current_time) <= 1
            and book.status == "active"
            and _same_passage(previous, position, percentage, index, text, spine)
        ):
            return None

        offset = get_float("ABS_PROGRESS_OFFSET_SECONDS", 0)
        target_time = round(ebook_time + offset, 2)
        to_audio = index > 0 and ebook_time > current_time + 1 and target_time > current_time + 1
        outgoing = None
        if current_time > ebook_time + 1:
            target = self.alignment.get_char_for_time(book.id, current_time)
            if target is None or target < index:
                raise ReaderError("This position is outside the available EPUB alignment.")
            if target > index:
                candidate = reading_position(target, text, spine)
                resolved = reading_offset(candidate, text, spine)
                if resolved > index:
                    outgoing = candidate
                    percentage = _aligned_progress(book, current_time, resolved, text)

        with self.reader.lock:
            book = self._active_book(link)
            if not book:
                return None
            if to_audio or outgoing:
                if (
                    self.reader.get_position(link.user_book_id) != position
                    or self._audio_position(book) != current_time
                ):
                    raise ReaderError("Reading progress changed during sync. PageKeeper will check again next cycle.")
                verified_epub(self.parser, book, digest)
            if book.status == "not_started":
                audio_pct = current_time / book.duration if book.duration else 0
                result = StatusMachine(self.db).promote_not_started(
                    book, max(percentage, audio_pct), container=container, source_label="BookFusion"
                )
                if not result or not result.get("success"):
                    return None
            if not self.reader.is_configured() or not self.audio.is_configured():
                return None
            if to_audio:
                if book.duration and target_time > book.duration:
                    raise ReaderError("The adjusted position exceeds the audiobook duration.")
                # Skipping ahead to the text is not listening time.
                result = self.audio.update_progress(book.abs_id, target_time, time_listened=0)
                if not result.get("success"):
                    raise ReaderError("Audiobookshelf did not accept the new position.")
                current_time = target_time
                record_write("ABS", book.abs_id, {"ts": current_time})
            elif outgoing:
                self.reader.put_position(link.user_book_id, outgoing)
                position = outgoing

            saved = self._save_position(book, position, percentage, current_time)
            return saved if to_audio else None
