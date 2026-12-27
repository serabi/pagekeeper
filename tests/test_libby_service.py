from unittest.mock import Mock

import pytest

from src.db.database_service import DatabaseService
from src.db.models import Book, HardcoverDetails, PendingSuggestion, State
from src.services.libby_service import LibbyService
from src.sync_clients.libby_sync_client import LibbySyncClient


@pytest.fixture
def libby_service(tmp_path):
    db = DatabaseService(str(tmp_path / "libby.db"))
    client = Mock()
    client.get_holds.return_value = []
    thunder = Mock()
    thunder.get_media.side_effect = lambda title_id: {"isbn": "123-456"} if title_id == "isbn" else {}
    thunder.extract_isbns.side_effect = lambda media: [media["isbn"]] if media else []
    thunder.extract_cover.return_value = None
    yield LibbyService(db, client, thunder)
    db.db_manager.close()


def loan(card, title_id, title="The Namesake", author="The Author"):
    return {
        "psn_key": f"{card}-{title_id}",
        "card_id": card,
        "title_id": title_id,
        "title": title,
        "authors": author,
    }


def test_same_title_editions_and_two_cards_persist(libby_service):
    db = libby_service.db
    first = db.save_book(Book(title="The Namesake", author="The Author"))
    second = db.save_book(Book(title="The Namesake", author="The Author"))
    db.save_hardcover_details(HardcoverDetails(book_id=second.id, isbn="123456"))
    libby_service.refresh([loan("a", "isbn"), loan("b", "isbn"), loan("c", "ambiguous")])
    restarted = LibbyService(db, libby_service.libby, libby_service.thunder)
    assert restarted.loan_keys(second.id) == ["a-isbn", "b-isbn"]
    assert restarted.loan_keys(first.id) == []
    items, _ = restarted.review_items()
    unmatched = next(item for item in items if item[-1] is None)
    assert restarted.review_loan(unmatched[0], first.id)
    assert restarted.loan_keys(first.id) == ["c-ambiguous"]
    linked = next(item for item in items if item[-1] == second.id)
    assert restarted.review_loan(linked[0], first.id)
    assert len(restarted.loan_keys(first.id)) == 2
    assert len(restarted.loan_keys(second.id)) == 1
    manual_key = next(key for key in restarted.loan_keys(first.id) if key != "c-ambiguous")
    restarted.refresh([])
    assert restarted.loan_keys(first.id) == []
    reread = LibbyService(db, libby_service.libby, libby_service.thunder)
    reread.refresh([loan(manual_key.split("-")[0], "isbn")])
    assert reread.loan_keys(first.id) == [manual_key]


def test_moving_the_only_loan_clears_the_old_books_libby_progress(libby_service):
    db = libby_service.db
    old = db.save_book(Book(title="The Namesake", author="The Author"))
    new = db.save_book(Book(title="The Namesake", author="The Author"))
    libby_service.refresh([loan("a", "no-isbn")])
    suggestion_id = libby_service.review_items()[0][0][0]
    libby_service.review_loan(suggestion_id, old.id)
    for client in ("libby", "abs"):
        db.save_state(State(book_id=old.id, client_name=client, percentage=0.4))

    libby_service.review_loan(suggestion_id, new.id)

    assert [state.client_name for state in db.get_states_for_book(old.id)] == ["abs"]


def test_book_with_two_loans_uses_the_furthest_position(libby_service):
    book = libby_service.db.save_book(Book(title="The Namesake", author="The Author"))
    libby_service.refresh([loan("a", "no-isbn"), loan("b", "no-isbn")])
    for item in libby_service.review_items()[0]:
        libby_service.review_loan(item[0], book.id)
    client = LibbySyncClient(libby_service.libby, ebook_parser=None, libby_service=libby_service)

    assert client.cached_pct(book, {"a-no-isbn": {"pct": 0.2}, "b-no-isbn": {"pct": 0.6}}) == 0.6


def test_different_author_and_hold_decisions_stay_resolved(libby_service, tmp_path):
    db = libby_service.db
    book = db.save_book(Book(title="The Namesake", author="A Different Author"))
    shelf = [loan("a", "no-isbn")]
    libby_service.libby.get_holds.return_value = [
        {"cardId": "a", "id": "hold-1", "title": "First Hold"},
        {"cardId": "a", "id": "hold-2", "title": "Second Hold"},
    ]
    libby_service.refresh(shelf)
    assert libby_service.loan_keys(book.id) == []
    items, _ = libby_service.review_items()
    ids = {item[2]: item[0] for item in items}
    assert libby_service.review_loan(ids["The Namesake"], None)
    assert libby_service.merge_tbr_items([ids["First Hold"]]) == 1
    assert libby_service.merge_tbr_items([ids["First Hold"]]) == 0
    assert libby_service.dismiss_tbr_items([ids["Second Hold"]]) == 1
    db.db_manager.close()
    db = DatabaseService(str(tmp_path / "libby.db"))
    try:
        restarted = LibbyService(db, libby_service.libby, libby_service.thunder)
        for _ in range(2):
            restarted.refresh(shelf)
        assert restarted.review_items()[0] == []
        assert [item[0] for item in restarted.review_items(include_unlinked=True)[0]] == [ids["The Namesake"]]
        assert [item.title for item in db.get_tbr_items()] == ["First Hold"]
    finally:
        db.db_manager.close()


def test_vanished_hold_leaves_inbox_and_returns_if_it_reappears(libby_service):
    hold = {"cardId": "a", "id": "hold-1", "title": "Gone Hold"}
    libby_service.libby.get_holds.return_value = [hold]
    libby_service.refresh([])
    assert [item[2] for item in libby_service.review_items()[0]] == ["Gone Hold"]

    libby_service.libby.get_holds.return_value = []
    libby_service.refresh([])
    assert libby_service.review_items()[0] == []

    libby_service.libby.get_holds.return_value = [hold]
    libby_service.refresh([])
    assert [item[2] for item in libby_service.review_items()[0]] == ["Gone Hold"]


def test_journal_accumulates_across_restarts_and_ends_once(libby_service):
    db = libby_service.db
    book = db.save_book(Book(title="The Namesake", author="The Author", status="active"))
    db.save_hardcover_details(HardcoverDetails(book_id=book.id, isbn="123456"))
    shelf = [loan("a", "isbn")]
    for seconds in (0, 120, 240, 360, 360):
        restarted = LibbyService(db, libby_service.libby, libby_service.thunder)
        restarted.refresh(shelf, {"a-isbn": {"reading_time": seconds}})
    restarted.refresh([])
    restarted.refresh([])
    assert restarted.loan_keys(book.id) == []
    entries = [entry.entry for entry in db.get_reading_journals(book.id)]
    assert len(entries) == 2
    assert any("~6 min" in entry for entry in entries)
    assert any("loan ended" in entry for entry in entries)
    assert db.get_book_by_id(book.id).status == "active"


def test_title_and_author_without_isbn_waits_for_review(libby_service):
    book = libby_service.db.save_book(Book(title="The Namesake", author="The Author"))
    libby_service.refresh([loan("a", "no-isbn")])
    assert libby_service.loan_keys(book.id) == []
    items, _ = libby_service.review_items()
    assert [(item[2], item[-1]) for item in items] == [("The Namesake", None)]


def test_unreadable_hold_list_keeps_the_inbox(libby_service):
    hold = {"cardId": "a", "id": "hold-1", "title": "Kept Hold"}
    libby_service.libby.get_holds.return_value = [hold]
    libby_service.refresh([])

    libby_service.libby.get_holds.return_value = None
    libby_service.refresh([])

    assert [item[2] for item in libby_service.review_items()[0]] == ["Kept Hold"]


def test_hidden_unlinked_loan_shows_in_unlinked_view(libby_service):
    libby_service.refresh([loan("a", "hidden-loan", title="Hidden Loan")])
    with libby_service.db.get_session() as session:
        session.query(PendingSuggestion).filter_by(source="libby_loan").update({"status": "hidden"})

    assert libby_service.review_items()[0] == []
    assert [item[2] for item in libby_service.review_items(include_unlinked=True)[0]] == ["Hidden Loan"]
