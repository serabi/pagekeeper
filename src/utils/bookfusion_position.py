"""Translate BookFusion positions to the text offsets used by PageKeeper's alignment."""

import hashlib
import re
from contextlib import contextmanager
from itertools import chain

from src.api.bookfusion_reader import ReaderError
from src.utils.epub_cfi import CfiError, body_point, find_chapter, read_cfi, resolve_point
from src.utils.epub_resolver import get_local_epub
from src.utils.managed_epub import MISSING_EPUB, managed_digest


def verified_epub(parser, book, expected_digest=None):
    """Bind a progress link to one local EPUB, including cached Grimmory files."""
    name = book.ebook_filename
    if not name or not name.lower().endswith(".epub"):
        raise ReaderError("Choose a book with a local EPUB first.", 409)
    if expected_digest is None:
        expected_digest = managed_digest(name)
    try:
        path = get_local_epub(name, parser.books_dir, parser.epub_cache_dir, require_unique=True)
        if not path:
            raise ReaderError("The paired EPUB must be available locally to sync progress.", 409)
        # A confirmed file digest remains valid when a reader links a separate device copy.
        if (
            expected_digest is None
            and parser.hash_method == "content"
            and re.fullmatch(r"[a-fA-F0-9]{32}", book.kosync_doc_id or "")
        ):
            if parser.get_kosync_id(path) != book.kosync_doc_id.lower():
                raise ReaderError("This file does not match the paired EPUB. Check the edition.", 409)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    except ValueError:
        raise ReaderError("Multiple EPUBs have this filename. Keep only the paired copy to sync.", 409) from None
    except OSError:
        if managed_digest(name):
            raise ReaderError(MISSING_EPUB, 409) from None
        raise ReaderError("Could not read the paired EPUB. Check its location.", 409) from None
    if expected_digest is not None and digest != expected_digest:
        raise ReaderError("The EPUB changed. Check the pairing and alignment, then relink this edition.", 409)
    return path, digest


@contextmanager
def _matching_edition():
    try:
        yield
    except CfiError:
        raise ReaderError("The BookFusion position does not match this EPUB. Check the linked edition.") from None


def has_page_position(position):
    return position.get("chapter_index") is not None and position.get("page_position_in_book") is not None


@_matching_edition()
def reading_offset(position, text, spine):
    """Prefer the start of a reported CFI. Only estimate when no CFI was supplied."""
    if not text or text.isspace() or not spine:
        raise CfiError()
    if position.get("cfi"):
        index, steps, offset = read_cfi(position["cfi"])
        if position.get("chapter_index") not in (None, index):
            raise CfiError()
        return resolve_point(find_chapter(spine, index), steps, offset)
    if has_page_position(position):
        index = position["chapter_index"]
        page = position["page_position_in_book"]
        if type(index) is not int or type(page) not in (float, int):
            raise CfiError()
        fraction = page * spine[-1]["spine_index"] - index
        if not -0.001 <= fraction <= 1.001:
            raise CfiError()
        chapter = find_chapter(spine, index)
        return chapter["start"] + round(min(1, max(0, fraction)) * (chapter["end"] - chapter["start"]))
    return round(len(text) * float(position["percentage"]) / 100)


@_matching_edition()
def reading_position(target, text, spine):
    if not text or not spine or not 0 <= target <= len(text):
        raise CfiError()
    page = next((i for i, item in enumerate(spine) if item["start"] <= target <= item["end"]), None)
    if page is None:
        raise CfiError()
    # Image-only pages have no text anchor. Prefer the next passage, then the end of the last one.
    for i in chain(range(page, len(spine)), range(page - 1, -1, -1)):
        chapter = spine[i]
        start, end = chapter["start"], chapter["end"]
        if start == end:
            continue
        point = body_point(chapter, min(end, max(target, start)))
        if point is None:
            continue
        offset, cfi = point
        index = chapter["spine_index"] - 1
        fraction = (offset - start) / (end - start)
        return {
            "percentage": round(offset * 100 / len(text), 4),
            "chapter_index": index,
            "page_position_in_book": round((index + fraction) / spine[-1]["spine_index"], 10),
            "cfi": cfi,
        }
    raise CfiError()
