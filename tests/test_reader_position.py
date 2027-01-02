"""A reader's stored position must lead to the passage they stopped at."""

import pytest
from ebooklib import epub

from src.api.grimmory_client import GrimmoryClient
from src.db.models import Book
from src.sync_clients.grimmory_sync_client import GrimmorySyncClient
from src.utils.ebook_utils import EbookParser


@pytest.fixture
def library(tmp_path):
    book = epub.EpubBook()
    book.set_identifier("positions")
    book.set_title("Positions")
    book.spine = []
    for name in ("one", "two"):
        chapter = epub.EpubHtml(title=name, file_name=f"Text/{name} part.xhtml")
        words = " ".join(f"{name}{n}" for n in range(1000))
        chapter.content = f"<html><body><h1>{name}</h1><p>{words}</p></body></html>"
        book.add_item(chapter)
        book.spine.append(chapter)
    book.add_item(epub.EpubNcx())
    epub.write_epub(str(tmp_path / "book.epub"), book)
    return EbookParser(tmp_path)


def _located(library, progress):
    """Follow Grimmory progress to the offset PageKeeper sends to the other readers."""
    client = GrimmorySyncClient(GrimmoryClient(), library)
    book = Book(ebook_filename="book.epub")
    state = client.get_service_state(book, None, "", {"book.epub": {"epubProgress": progress}})
    return client.get_locator_from_text(client.get_text_from_current_state(book, state), "book.epub", 0.5)


@pytest.mark.parametrize(
    "position",
    [
        pytest.param({"cfi": "CFI"}, id="web reader"),
        pytest.param({"href": "OEBPS/Text/two%20part.xhtml#kobo.1.1", "contentSourceProgressPercent": 50}, id="kobo"),
        pytest.param({"cfi": "epubcfi(/6/98!/4/2/1:0)"}, id="cfi from another edition"),
        pytest.param({}, id="percentage only"),
    ],
)
def test_grimmory_position_reaches_the_same_passage(library, position):
    text, spine = library.extract_text_and_map("book.epub")
    chapter = spine[1]
    target = (chapter["start"] + chapter["end"]) // 2
    # Only positions without a usable locator depend on the book percentage.
    precise = "href" in position or position.get("cfi") == "CFI"
    percentage = 10 if precise else target * 100 / len(text)
    if position.get("cfi") == "CFI":
        phrase = text[target : target + 200]
        position = {"cfi": library.find_text_location("book.epub", phrase).cfi}

    result = _located(library, {"percentage": percentage, **position})

    assert result.match_index == pytest.approx(target, abs=10)
