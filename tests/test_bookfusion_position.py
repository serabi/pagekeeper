import pytest
from ebooklib import epub

from src.api.bookfusion_reader import ReaderError
from src.utils.bookfusion_position import reading_offset, reading_position
from src.utils.ebook_utils import EbookParser


def _parse_epub(tmp_path, *pages):
    book = epub.EpubBook()
    book.set_identifier("points")
    book.set_title("Points")
    book.set_language("en")
    book.spine = []
    for n, markup in enumerate(pages):
        chapter = epub.EpubHtml(title=str(n), file_name=f"page{n}.xhtml", lang="en")
        chapter.content = f"<html><body>{markup}</body></html>"
        book.add_item(chapter)
        book.spine.append(chapter)
    book.add_item(epub.EpubNcx())
    path = tmp_path / "points.epub"
    epub.write_epub(str(path), book)
    return EbookParser(tmp_path).extract_text_and_map(path)


def test_bookfusion_text_offsets_across_epub_comments(tmp_path):
    text, spine = _parse_epub(
        tmp_path, "<p><!-- intro -->A\U00010400<!-- page -->Next<em>word</em>Hi <!-- split -->again</p>"
    )

    # One CFI text chunk on each side of the emphasis. Comments take no space.
    for word, point in (("A", "1:0"), ("Next", "1:3"), ("ext", "1:4"), ("again", "3:3")):
        target = text.index(word)
        position = reading_position(target, text, spine)
        assert position["cfi"] == f"epubcfi(/6/2!/4/2/{point})"
        assert reading_offset(position, text, spine) == target

    # The parser adds a separator at the comment. The EPUB has a single boundary.
    separator = text.index("Next") - 1
    boundary = reading_position(separator, text, spine)
    assert reading_offset(boundary, text, spine) == separator + 1

    for invalid in (2, 8):  # Inside the surrogate pair or beyond the first chunk.
        with pytest.raises(ReaderError):
            reading_offset({"cfi": f"epubcfi(/6/2!/4/2/1:{invalid})"}, text, spine)


def test_audio_targets_on_image_pages_use_nearby_text(tmp_path):
    image = '<div><img src="illustration.jpg" alt=""/></div>'
    text, spine = _parse_epub(tmp_path, image, "<p>Start</p>", image, "<p>Continue</p>", image)
    for page, chapter, edge in ((0, 1, "start"), (2, 3, "start"), (4, 3, "end")):
        position = reading_position(spine[page]["start"], text, spine)
        assert position["chapter_index"] == chapter
        assert reading_offset(position, text, spine) == spine[chapter][edge]
        assert reading_offset({**position, "cfi": None}, text, spine) == spine[chapter][edge]

    text, spine = _parse_epub(tmp_path, image, image)
    with pytest.raises(ReaderError):
        reading_position(0, text, spine)


def test_reader_image_location_requires_a_real_element(tmp_path):
    text, spine = _parse_epub(tmp_path, '<div><img src="cover.jpg" alt=""/></div>', "<p>Start</p>")
    assert reading_offset({"cfi": "epubcfi(/6/2!/4/2/2)"}, text, spine) == 0
    for invalid in ("/2/4", "/2/2:1", "/2/2/1:0"):
        with pytest.raises(ReaderError):
            reading_offset({"cfi": f"epubcfi(/6/2!/4{invalid})"}, text, spine)
