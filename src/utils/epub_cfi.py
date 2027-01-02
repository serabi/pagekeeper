"""Translate between EPUB CFIs and offsets in the text from EbookParser.extract_text_and_map."""

import re

from bs4 import BeautifulSoup, CData, NavigableString, Tag


class CfiError(ValueError):
    """The CFI is malformed or does not point into this EPUB."""


def read_cfi(cfi):
    if not isinstance(cfi, str) or len(cfi) > 4096 or not cfi.startswith("epubcfi(") or not cfi.endswith(")"):
        raise CfiError()
    # Assertions can contain escaped punctuation, including commas in range CFIs.
    path = re.sub(r"\[(?:\^.|[^\]^])*\]", "", cfi[8:-1])
    parts = path.split(",")
    if len(parts) == 3:
        path = parts[0] + parts[1]
    match = re.fullmatch(r"/6/(\d+)!/4((?:/\d+)*)(?::(\d+))?(?:;s=[ab])?", path)
    if not match:
        raise CfiError()
    spine, steps, offset = match.groups()
    item = int(spine)
    if not item or item % 2:
        raise CfiError()
    return item // 2 - 1, [int(n) for n in steps.split("/") if n], int(offset or 0)


def find_chapter(spine, index):
    chapter = next((part for part in spine if part["spine_index"] == index + 1), None)
    if not chapter or chapter["end"] < chapter["start"]:
        raise CfiError()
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
        raise CfiError()
    return point


def resolve_point(chapter, steps, offset):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    node = soup.body
    if not node:
        raise CfiError()
    for step in steps:
        if not isinstance(node, Tag) or step <= 0:
            raise CfiError()
        node, offset = _resolve_step(node, step, offset)
    if isinstance(node, Tag) and not offset and not soup.body.get_text(strip=True):
        return chapter["start"]
    for string, start, leading, length in _strings(soup, chapter):
        if isinstance(node, Tag) and any(parent is node for parent in string.parents):
            if offset:
                raise CfiError()
            return start
        if node is string:
            encoded = string.encode("utf-16-le")
            if offset * 2 > len(encoded):
                raise CfiError()
            try:
                chars = len(encoded[: offset * 2].decode("utf-16-le"))
            except UnicodeDecodeError:
                raise CfiError() from None
            return start + min(length, max(0, chars - leading))
    raise CfiError()


def body_point(chapter, target):
    soup = BeautifulSoup(chapter["content"], "html.parser")
    body = soup.body
    if not body:
        raise CfiError()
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
                raise CfiError()
            node = node.parent
        cfi = f"epubcfi(/6/{chapter['spine_index'] * 2}!/4/{'/'.join(reversed(steps))}:{units})"
        return target, cfi
    return None
