"""Storyteller v3 progression documents and Readium publication resources."""

import math
import re
from datetime import datetime
from urllib.parse import quote, unquote, urlsplit

from defusedxml import ElementTree

FORMATS = ("readaloud", "ebook", "audiobook")


def available_formats(book):
    for name in FORMATS:
        asset = book.get(name)
        if not asset or asset.get("missing") or not asset.get("filepath"):
            continue
        if name != "readaloud" or asset.get("status") == "ALIGNED":
            yield name


def alignment_status(book):
    """Return the state of the read-aloud edition, or None if it has not been requested."""
    asset = book.get("readaloud") or {}
    status = asset.get("status")
    if status in ("QUEUED", "PROCESSING") or asset.get("restartPending"):
        return "processing"
    if status == "ALIGNED":
        return "ready" if asset.get("filepath") and not asset.get("missing") else "failed"
    if status in ("ERROR", "STOPPED"):
        return "failed"
    return None


def parse_progress(document):
    pct = float(document["progression"])
    modified = datetime.fromisoformat(document["modified"])
    if not 0 <= pct <= 1 or modified.tzinfo is None:
        raise ValueError("Invalid Storyteller progression")
    timestamp = int(round(modified.timestamp() * 1000))
    anchor = (None, None)
    for reference in document["references"]:
        path, _, fragment = reference.partition("#")
        if not path or not fragment or fragment.startswith("t="):
            continue
        if re.fullmatch(r"char=\d+(?:,\d+)?", fragment):
            return pct, timestamp, path, fragment.split(",")[0]
        anchor = (path, unquote(fragment))
    return pct, timestamp, *anchor


def resource_path(href):
    """Only allow paths inside the publication, even when the manifest is malformed."""
    url = urlsplit(href)
    path = unquote(url.path)
    if url.scheme or url.netloc or "\\" in path or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("Invalid Storyteller publication path")
    return quote(path, safe="/")


def _body(xhtml):
    body = ElementTree.fromstring(xhtml).find(".//{*}body")
    if body is None:
        raise ValueError("Missing XHTML body")
    return body


def chapter_text(xhtml):
    """Match Storyteller's DOM character count, including empty elements and whitespace."""

    def parts(node):
        if node.text:
            yield node.text
        elif not len(node):
            yield " "
        for child in node:
            yield from parts(child)
            if child.tail:
                yield child.tail

    return "".join(parts(_body(xhtml)))


def character_offset(text, fraction):
    # Storyteller counts UTF-16 code units. Keep the point inside the last text node at 100%.
    index = min(int(len(text) * fraction), len(text) - 1)
    while index > 0 and text[index].isspace():
        index -= 1
    if index == 0:
        index = len(text) - len(text.lstrip())
    return len(text[:index].encode("utf-16-le")) // 2


def text_at_offset(text, offset):
    return text.encode("utf-16-le")[offset * 2 : offset * 2 + 800].decode("utf-16-le", errors="ignore").strip()


def chapter_location(positions, percentage, locator):
    """Translate a local spine href or a percentage into a remote chapter and fraction."""
    if locator and locator.href and locator.chapter_progress is not None:
        local = unquote(locator.href).lstrip("/")
        matches = {
            p["href"] for p in positions if unquote(p["href"]) == local or unquote(p["href"]).endswith("/" + local)
        }
        if len(matches) == 1:
            return matches.pop(), min(1.0, max(0.0, locator.chapter_progress))

    chapters = {}
    for position in positions:
        chapters.setdefault(position["href"], float(position["locations"]["totalProgression"]))
    end = 1.0
    for href, start in reversed(chapters.items()):
        if start <= percentage:
            return href, (percentage - start) / (end - start) if end > start else 0.0
        end = start
    raise ValueError("Storyteller has no reading position for this book")


def matching_audio(tracks, duration):
    durations = [float(track.get("duration") or 0) for track in tracks]
    if not duration or not durations or not all(math.isfinite(t) and t > 0 for t in durations):
        return False
    return abs(sum(durations) - duration) <= max(1, duration * 0.01)


def audio_fraction(tracks, references, duration):
    """Map a track-local media fragment back to the same edition in Audiobookshelf."""
    if not matching_audio(tracks, duration):
        return None
    durations = [float(track["duration"]) for track in tracks]
    total = sum(durations)
    for reference in references:
        path, _, fragment = reference.partition("#t=")
        if not fragment:
            continue
        start = float(fragment.split(",")[0])
        for index, track in enumerate(tracks):
            if unquote(path) == unquote(track["href"]) and 0 <= start <= durations[index]:
                return (sum(durations[:index]) + start) / total
    return None


def audio_reference(tracks, percentage):
    durations = [float(track["duration"]) for track in tracks]
    if not durations or not all(math.isfinite(t) and t > 0 for t in durations):
        raise ValueError("Missing Storyteller track durations")
    remaining = sum(durations) * percentage
    for track, duration in zip(tracks, durations, strict=True):
        if remaining < duration or track is tracks[-1]:
            return f"{resource_path(track['href'])}#t={min(remaining, duration):.3f}"
        remaining -= duration


def _clips(nodes):
    for node in nodes:
        if node.get("children"):
            yield from _clips(node["children"])
        elif node.get("audioref") and node.get("textref"):
            yield node


def chapter_clips(navigation, xhtml):
    by_id = {node.get("id"): node for node in _body(xhtml).iter() if node.get("id")}
    for clip in _clips(navigation["guided"]):
        track, _, times = clip["audioref"].partition("#t=")
        start, end = map(float, times.split(","))
        if not (0 <= start < end and math.isfinite(end)):
            continue
        fragment = unquote(clip["textref"].partition("#")[2])
        node = by_id.get(fragment)
        if node is None:
            continue
        text = " ".join("".join(node.itertext()).split())
        if text:
            yield unquote(track), start, end, fragment, text


def transcript_from_clips(clips, tracks):
    """Track times restart at file boundaries, which may fall in the middle of a sentence."""
    offsets = {}
    elapsed = 0.0
    for track in tracks:
        offsets[unquote(track["href"]).split("/")[-1]] = elapsed
        duration = float(track.get("duration") or 0)
        if not math.isfinite(duration) or duration <= 0:
            offsets.clear()
            break
        elapsed += duration

    segments = []
    previous = None
    offset = 0.0
    for track, start, end, fragment, text in clips:
        if not previous or track != previous[0]:
            offset = offsets.get(track.split("/")[-1], segments[-1]["end"] if segments else 0.0)
        begin, finish = round(start + offset, 3), round(end + offset, 3)
        if previous and previous[0] != track and previous[1] == fragment and segments[-1]["text"] == text:
            segments[-1]["end"] = finish
        else:
            segments.append({"start": begin, "end": finish, "text": text})
        previous = track, fragment
    return segments
