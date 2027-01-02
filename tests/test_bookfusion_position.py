import pytest
from ebooklib import epub

from src.api.bookfusion_reader import ReaderError
from src.utils.bookfusion_position import reading_offset, reading_position
from src.utils.ebook_utils import EbookParser


def test_bookfusion_text_offsets_across_epub_comments(tmp_path):
    book = epub.EpubBook()
    book.set_identifier("comments")
    book.set_title("Comments")
    book.set_language("en")
    chapter = epub.EpubHtml(title="One", file_name="one.xhtml", lang="en")
    chapter.content = "<p><!-- intro -->A\U00010400<!-- page -->Next<em>word</em>Hi <!-- split -->again</p>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.spine = [chapter]
    path = tmp_path / "comments.epub"
    epub.write_epub(str(path), book)
    text, spine = EbookParser(tmp_path).extract_text_and_map(path)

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
