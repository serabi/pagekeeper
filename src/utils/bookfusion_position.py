"""Translate EPUB CFI points to the text offsets used by PageKeeper's alignment."""

import hashlib
import re

from bs4 import BeautifulSoup, Tag

from src.api.bookfusion_reader import ReaderError
from src.utils.epub_resolver import get_local_epub
from src.utils.managed_epub import MISSING_EPUB, managed_digest


def verified_epub(parser, book, expected_digest=None):
    """Bind a progress link to one local EPUB, including cached Grimmory files."""
    name = book.ebook_filename
    if not name or not name.lower().endswith(".epub"):
        raise ReaderError("Choose a book with a local EPUB first.", 409)
    try:
        path = get_local_epub(name, parser.books_dir, parser.epub_cache_dir, require_unique=True)
        if not path:
            raise ReaderError("The paired EPUB must be available locally to sync progress.", 409)
        if parser.hash_method == "content" and re.fullmatch(r"[a-fA-F0-9]{32}", book.kosync_doc_id or ""):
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
    if not chapter or chapter["end"] <= chapter["start"]:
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


def _resolve_point(chapter, steps, offset):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    node = soup.body
    if not node:
        raise _invalid()
    for step in steps:
        if not isinstance(node, Tag) or step <= 0:
            raise _invalid()
        # Even steps select elements, odd steps select the intervening text.
        number = 1
        for child in node.children:
            if isinstance(child, Tag):
                number += 1
                if step == number:
                    break
                number += 1
            elif number == step and child.strip():
                break
        else:
            raise _invalid()
        node = child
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


def reading_offset(position, text, spine):
    """Prefer the start of a reported CFI. Only estimate when no CFI was supplied."""
    if not text or not spine:
        raise _invalid()
    if position.get("cfi"):
        index, steps, offset = _read_cfi(position["cfi"])
        if position.get("chapter_index") not in (None, index):
            raise _invalid()
        return _resolve_point(_chapter(spine, index), steps, offset)
    index = position.get("chapter_index")
    page = position.get("page_position_in_book")
    if index is not None and page is not None:
        if type(index) is not int or type(page) not in (float, int):
            raise _invalid()
        fraction = page * spine[-1]["spine_index"] - index
        if not -0.001 <= fraction <= 1.001:
            raise _invalid()
        chapter = _chapter(spine, index)
        return chapter["start"] + round(min(1, max(0, fraction)) * (chapter["end"] - chapter["start"]))
    return round(len(text) * float(position["percentage"]) / 100)


def _point_cfi(chapter, target, index):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    body = soup.body
    for string, start, leading, length in _strings(soup, chapter):
        if target > start + length or not any(parent is body for parent in string.parents):
            continue
        chars = leading + max(0, target - start)
        units = len(string[:chars].encode("utf-16-le")) // 2
        node = string
        steps = []
        while node is not body:
            preceding = sum(isinstance(s, Tag) for s in node.previous_siblings)
            steps.append(str(2 * preceding + (2 if isinstance(node, Tag) else 1)))
            node = node.parent
        return f"epubcfi(/6/{(index + 1) * 2}!/4/{'/'.join(reversed(steps))}:{units})"
    raise _invalid()


def reading_position(target, text, spine):
    if not text or not spine or not 0 <= target <= len(text):
        raise _invalid()
    chapter = next((item for item in spine if item["start"] <= target <= item["end"]), None)
    if not chapter or chapter["end"] <= chapter["start"]:
        raise _invalid()
    index = chapter["spine_index"] - 1
    fraction = (target - chapter["start"]) / (chapter["end"] - chapter["start"])
    return {
        "percentage": round(target * 100 / len(text), 4),
        "chapter_index": index,
        "page_position_in_book": round((index + fraction) / spine[-1]["spine_index"], 10),
        "cfi": _point_cfi(chapter, target, index),
    }
