"""Translate EPUB CFI points to the text offsets used by PageKeeper's alignment."""

import hashlib
import re
from itertools import chain

from bs4 import BeautifulSoup, CData, NavigableString, Tag

from src.api.bookfusion_reader import ReaderError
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


def _invalid():
    return ReaderError("The BookFusion position does not match this EPUB. Check the linked edition.")


def _read_cfi(cfi):
    if not isinstance(cfi, str) or len(cfi) > 4096 or not cfi.startswith("epubcfi(") or not cfi.endswith(")"):
        raise _invalid()
    # Assertions can contain escaped punctuation, including commas in range CFIs.
    path = re.sub(r"\[(?:\^.|[^\]^])*\]", "", cfi[8:-1])
    parts = path.split(",")
    if len(parts) == 3:
        path = parts[0] + parts[1]
    match = re.fullmatch(r"/6/(\d+)!/4((?:/\d+)*)(?::(\d+))?(?:;s=[ab])?", path)
    if not match:
        raise _invalid()
    spine, steps, offset = match.groups()
    item = int(spine)
    if not item or item % 2:
        raise _invalid()
    return item // 2 - 1, [int(n) for n in steps.split("/") if n], int(offset or 0)


def _chapter(spine, index):
    chapter = next((part for part in spine if part["spine_index"] == index + 1), None)
    if not chapter or chapter["end"] < chapter["start"]:
        raise _invalid()
    return chapter


def _strings(soup, chapter):
    # Keep exactly the same whitespace and separators as EbookParser.extract_text_and_map.
    start = chapter["start"]
    for string in soup.strings:
        text = string.strip()
        if text:
            yield string, start, len(string) - len(string.lstrip()), len(text)
            start += len(text) + 1


def _cfi_children(parent):
    """Comments split BeautifulSoup strings, but only elements start a new CFI text chunk."""
    step = 1
    units = 0
    for child in parent.children:
        if isinstance(child, Tag):
            yield child, step + 1, 0
            step += 2
            units = 0
        elif type(child) in (NavigableString, CData):
            yield child, step, units
            units += len(child.encode("utf-16-le")) // 2


def _resolve_step(parent, step, offset):
    point = None
    end = 0
    for child, number, start in _cfi_children(parent):
        if number > step:
            break
        if number != step:
            continue
        if isinstance(child, Tag):
            return child, offset
        end = start + len(child.encode("utf-16-le")) // 2
        if child.strip() and (point is None or start <= offset):
            point = child, max(0, min(offset, end) - start)
    if point is None or offset > end:
        raise _invalid()
    return point


def _resolve_point(chapter, steps, offset):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    node = soup.body
    if not node:
        raise _invalid()
    for step in steps:
        if not isinstance(node, Tag) or step <= 0:
            raise _invalid()
        node, offset = _resolve_step(node, step, offset)
    if isinstance(node, Tag) and not offset and not soup.body.get_text(strip=True):
        return chapter["start"]
    for string, start, leading, length in _strings(soup, chapter):
        if isinstance(node, Tag) and any(parent is node for parent in string.parents):
            if offset:
                raise _invalid()
            return start
        if node is string:
            encoded = string.encode("utf-16-le")
            if offset * 2 > len(encoded):
                raise _invalid()
            try:
                chars = len(encoded[: offset * 2].decode("utf-16-le"))
            except UnicodeDecodeError:
                raise _invalid() from None
            return start + min(length, max(0, chars - leading))
    raise _invalid()


def has_page_position(position):
    return position.get("chapter_index") is not None and position.get("page_position_in_book") is not None


def reading_offset(position, text, spine):
    """Prefer the start of a reported CFI. Only estimate when no CFI was supplied."""
    if not text or text.isspace() or not spine:
        raise _invalid()
    if position.get("cfi"):
        index, steps, offset = _read_cfi(position["cfi"])
        if position.get("chapter_index") not in (None, index):
            raise _invalid()
        return _resolve_point(_chapter(spine, index), steps, offset)
    if has_page_position(position):
        index = position["chapter_index"]
        page = position["page_position_in_book"]
        if type(index) is not int or type(page) not in (float, int):
            raise _invalid()
        fraction = page * spine[-1]["spine_index"] - index
        if not -0.001 <= fraction <= 1.001:
            raise _invalid()
        chapter = _chapter(spine, index)
        return chapter["start"] + round(min(1, max(0, fraction)) * (chapter["end"] - chapter["start"]))
    return round(len(text) * float(position["percentage"]) / 100)


def _body_point(chapter, target):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    body = soup.body
    if not body:
        raise _invalid()
    for string, start, leading, length in _strings(soup, chapter):
        if target > start + length or not any(parent is body for parent in string.parents):
            continue
        target = max(target, start)
        chars = leading + target - start
        units = len(string[:chars].encode("utf-16-le")) // 2
        node = string
        steps = []
        while node is not body:
            for child, step, prefix in _cfi_children(node.parent):
                if child is node:
                    steps.append(str(step))
                    units += prefix
                    break
            else:
                raise _invalid()
            node = node.parent
        cfi = f"epubcfi(/6/{chapter['spine_index'] * 2}!/4/{'/'.join(reversed(steps))}:{units})"
        return target, cfi
    return None


def reading_position(target, text, spine):
    if not text or not spine or not 0 <= target <= len(text):
        raise _invalid()
    page = next((i for i, item in enumerate(spine) if item["start"] <= target <= item["end"]), None)
    if page is None:
        raise _invalid()
    # Image-only pages have no text anchor. Prefer the next passage, then the end of the last one.
    for i in chain(range(page, len(spine)), range(page - 1, -1, -1)):
        chapter = spine[i]
        start, end = chapter["start"], chapter["end"]
        if start == end:
            continue
        point = _body_point(chapter, min(end, max(target, start)))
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
    raise _invalid()
