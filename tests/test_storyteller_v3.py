from threading import Lock

from src.api import storyteller_readium as readium
from src.api.storyteller_api import StorytellerAPIClient
from src.db.database_service import DatabaseService
from src.db.models import Base, Book, DatabaseManager, State, StorytellerSubmission
from src.db.storyteller_repository import StorytellerRepository
from src.services.progress_reset_service import ProgressResetService
from src.sync_clients.storyteller_sync_client import StorytellerSyncClient
from src.sync_clients.sync_client_interface import LocatorResult
from src.utils.ebook_utils import EbookParser

TRACKS = (
    {"href": "part 1.mp3", "duration": 20},
    {"href": "part 2.mp3", "duration": 30},
)


def test_guided_navigation_joins_a_sentence_across_tracks():
    chapter = b'<html><body><span id="s1">It <em>began</em> here.</span><span id="s2">Later.</span></body></html>'
    navigation = {
        "guided": [
            {
                "children": [
                    {"audioref": "Audio/part%201.mp3#t=16,19.9", "textref": "intro.xhtml#s1"},
                    {"audioref": "Audio/part%202.mp3#t=0,0.35", "textref": "intro.xhtml#s1"},
                    {"audioref": "Audio/part%202.mp3#t=0.4,2", "textref": "intro.xhtml#s2"},
                ]
            }
        ]
    }

    clips = readium.chapter_clips(navigation, chapter)
    assert readium.transcript_from_clips(clips, TRACKS) == [
        {"start": 16, "end": 20.35, "text": "It began here."},
        {"start": 20.4, "end": 22, "text": "Later."},
    ]


def test_audio_reference_preserves_seconds_only_for_matching_editions():
    reference = readium.audio_reference(TRACKS, 0.65)
    assert reference == "part%202.mp3#t=12.500"
    assert readium.audio_fraction(TRACKS, [reference], 50) == 0.65
    assert readium.audio_fraction(TRACKS, [reference], 72) is None


def test_readium_position_uses_spine_href_and_utf16_offset():
    positions = [
        {"href": "EPUB/cover.xhtml", "locations": {"totalProgression": 0.0}},
        {"href": "EPUB/Text/part%201.xhtml", "locations": {"totalProgression": 0.6}},
    ]
    locator = LocatorResult(percentage=0.4, href="Text/part 1.xhtml", chapter_progress=0.5)
    href, fraction = readium.chapter_location(positions, locator.percentage, locator)
    assert href == "EPUB/Text/part%201.xhtml"
    text = readium.chapter_text("<html><body><p>A𝄞B<br/>Next</p></body></html>")
    offset = readium.character_offset(text, fraction)
    assert offset == 5
    assert readium.text_at_offset(text, offset) == "Next"


def test_relink_discards_only_the_old_reader_and_rejects_late_upload(tmp_path):
    manager = DatabaseManager(str(tmp_path / "relink.db"))
    Base.metadata.create_all(manager.engine)
    repo = StorytellerRepository(manager)
    try:
        with repo.get_session() as session:
            book = Book(abs_id="item", status="active", sync_mode="ebook_only", storyteller_uuid="old")
            session.add(book)
            session.flush()
            book_id = book.id
            session.add(State(book_id=book_id, client_name="storyteller", percentage=0.8))
            session.add(State(book_id=book_id, client_name="kosync", percentage=0.7))
        pending = repo.save_storyteller_submission(StorytellerSubmission(book_id=book_id, storyteller_uuid="late"))

        repo.set_storyteller_link(book_id, "new")
        assert not repo.update_storyteller_submission_status(pending.id, "ready")
        assert repo.attach_ready_storyteller_submission(book_id, pending.id) is None
        with repo.get_session() as session:
            book = session.get(Book, book_id)
            assert (book.storyteller_uuid, book.status) == ("new", "active")
            assert [(state.client_name, state.percentage) for state in book.states] == [("kosync", 0.7)]
    finally:
        manager.close()


def test_clear_progress_skips_unlinked_storyteller(tmp_path):
    database = DatabaseService(str(tmp_path / "clear.db"))
    client = StorytellerSyncClient(StorytellerAPIClient(), EbookParser(tmp_path))
    reset = ProgressResetService(database, None, {"Storyteller": client}, Lock(), set(), Lock())
    try:
        book = database.save_book(Book(title="An unlinked ebook", sync_mode="ebook_only", status="active"))
        result = reset.clear_progress(book.id)
        assert result["client_reset_results"] == {}
        assert database.get_states_for_book(book.id) == []
    finally:
        database.db_manager.close()
