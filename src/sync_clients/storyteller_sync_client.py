import logging
import os

from src.api.storyteller_api import StorytellerAPIClient
from src.api.storyteller_readium import matching_audio
from src.db.models import Book, State
from src.sync_clients.sync_client_interface import (
    LocatorResult,
    ServiceState,
    SyncClient,
    SyncResult,
    UpdateProgressRequest,
)
from src.utils.ebook_utils import EbookParser

logger = logging.getLogger(__name__)


class StorytellerSyncClient(SyncClient):
    accepts_unaligned_progress = True

    def __init__(self, storyteller_client: StorytellerAPIClient, ebook_parser: EbookParser, database_service=None):
        super().__init__(ebook_parser)
        self.storyteller_client = storyteller_client
        self.ebook_parser = ebook_parser
        self.database_service = database_service
        self.delta_kosync_thresh = float(os.getenv("SYNC_DELTA_KOSYNC_PERCENT", 1)) / 100.0

    def is_configured(self) -> bool:
        return self.storyteller_client.is_configured()

    def check_connection(self):
        return self.storyteller_client.check_connection()

    def get_audio_percentage(self, book, state):
        try:
            pct = self.storyteller_client.get_audio_percentage(
                book.storyteller_uuid, state.current["ts"], book.duration
            )
            return pct if isinstance(pct, (int, float)) and 0 <= pct <= 1 else None
        except Exception as exc:
            logger.debug("Storyteller audio reference unavailable: %s", exc)
            return None

    def get_supported_sync_types(self) -> set:
        """Storyteller participates in both audiobook and ebook sync modes."""
        return {"audiobook", "ebook"}

    def get_service_state(
        self, book: Book, prev_state: State | None, title_snip: str = "", bulk_context: dict = None
    ) -> ServiceState | None:
        # [Tri-Link Fix] Strict UUID Sync Only
        uuid = book.storyteller_uuid

        if not uuid or not self.is_configured():
            return None

        st_pct, st_ts, st_href, st_frag = None, None, None, None

        try:
            if bulk_context and uuid in bulk_context:
                position = bulk_context[uuid]
                st_pct, st_ts, st_href, st_frag = (position[k] for k in ("pct", "ts", "href", "frag"))
            else:
                st_pct, st_ts, st_href, st_frag = self.storyteller_client.get_position_details(uuid)
        except Exception as e:
            logger.debug(f"'{title_snip}' Storyteller UUID fetch failed for '{uuid}': {e}")
            return None

        # Calculate delta
        prev_storyteller_pct = (prev_state.percentage or 0) if prev_state else 0

        # If st_pct is None here, it means the book exists but has no position yet.
        # Request failures are handled above by returning None for the whole service state.
        if st_pct is None:
            st_pct = 0.0
            st_ts = 0
            delta = 0  # No movement
        else:
            delta = abs(st_pct - prev_storyteller_pct)

        return ServiceState(
            current={"pct": st_pct, "ts": st_ts, "href": st_href, "frag": st_frag},
            previous_pct=prev_storyteller_pct,
            delta=delta,
            threshold=self.delta_kosync_thresh,
            is_configured=self.storyteller_client.is_configured(),
            display=("Storyteller", "{prev:.4%} -> {curr:.4%}"),
            value_formatter=lambda v: f"{v * 100:.4f}%",
        )

    def get_text_from_current_state(self, book: Book, state: ServiceState) -> str | None:
        epub = book.ebook_filename
        if not epub:
            return None
        pct = state.current["pct"]
        href, fragment = state.current.get("href"), state.current.get("frag")
        if href and fragment and 0 < pct < 1:
            if fragment.startswith("char="):
                try:
                    text = self.storyteller_client.get_position_text(book.storyteller_uuid, href, fragment)
                except Exception as exc:
                    logger.debug("Storyteller chapter unavailable: %s", exc)
                    text = None
                if text and len(text.split()) >= 4:
                    return text
            else:
                text = self.ebook_parser.resolve_locator_id(epub, href, fragment)
                if text:
                    return text
        # A centered excerpt would locate its beginning, up to 400 characters before the reader.
        path = self.ebook_parser.resolve_book_path(epub)
        full_text, _ = self.ebook_parser.extract_text_and_map(path)
        index = int(len(full_text) * pct)
        return full_text[index : index + 400] or full_text[-400:]

    def get_locator_from_text(self, txt, epub_file_name, hint_percentage):
        if hint_percentage in (0, 1):
            locator = self._resolve_from_percentage(epub_file_name, hint_percentage)
            if locator:
                locator.perfect_ko_xpath = self.ebook_parser.get_perfect_ko_xpath(epub_file_name, locator.match_index)
            return locator
        return super().get_locator_from_text(txt, epub_file_name, hint_percentage)

    def update_progress(self, book: Book, request: UpdateProgressRequest) -> SyncResult:
        epub = book.ebook_filename
        locator = request.locator_result
        pct = locator.percentage
        if not book.storyteller_uuid or not self.is_configured():
            return SyncResult(pct, False)
        if epub and not locator.href and request.txt:
            enriched = self.ebook_parser.find_text_location(epub, request.txt, hint_percentage=pct)
            if enriched and enriched.href:
                locator = enriched
        if epub and not locator.href:
            locator = self._resolve_from_percentage(epub, pct) or locator

        audio_tracks = None
        if request.audio_percentage is not None and book.duration:
            tracks = self.storyteller_client.get_audio_tracks(book.storyteller_uuid)
            if matching_audio(tracks, book.duration):
                audio_tracks = tracks
                pct = request.audio_percentage
        success = self.storyteller_client.update_position(
            book.storyteller_uuid, pct, locator, audio_tracks=audio_tracks
        )
        if success:
            from src.services.write_tracker import record_write

            record_write("Storyteller", book.id, {"pct": pct})
        return SyncResult(pct, success)

    def _resolve_from_percentage(self, epub: str, pct: float) -> LocatorResult | None:
        """Find which spine item href contains the given percentage."""
        try:
            book_path = self.ebook_parser.resolve_book_path(epub)
            full_text, spine_map = self.ebook_parser.extract_text_and_map(book_path)
            if not full_text or not spine_map:
                return None
            target_index = int(len(full_text) * pct)
            for item in spine_map:
                if item["start"] <= target_index <= item["end"] and item["end"] > item["start"]:
                    return LocatorResult(
                        percentage=pct,
                        href=item["href"],
                        match_index=target_index,
                        chapter_progress=(target_index - item["start"]) / (item["end"] - item["start"]),
                    )
        except Exception as e:
            logger.debug(f"Failed to resolve href from percentage {pct:.4f} for '{epub}': {e}")
        return None
