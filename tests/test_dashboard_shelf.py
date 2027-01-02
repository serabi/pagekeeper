from src.db.database_service import DatabaseService
from src.db.models import Book, State


def test_continue_reading_spans_pages_without_changing_library_results(flask_app, tmp_path):
    database = DatabaseService(tmp_path / "shelf.db")
    flask_app.config["database_service"] = database
    try:
        with database.get_session() as session:
            for index in range(48):
                book = Book(abs_id=f"book-{index}", title=f"Volume {index:02}", status="active", sync_mode="ebook_only")
                session.add(book)
                session.flush()
                session.add(State(
                    book_id=book.id, abs_id=book.abs_id, client_name="abs",
                    percentage=1 if index == 47 else 0.5, last_updated=1000 + index,
                ))

        client = flask_app.test_client()
        page = client.get("/").get_data(as_text=True)
        assert "Continue reading" in page
        shelf, library = page.split('id="all-books-grid"')
        assert shelf.index("Volume 46") < shelf.index("Volume 37")
        assert "Volume 36" not in shelf and "Volume 47" not in shelf
        assert "Volume 35" in library and "Volume 36" not in library
        assert "Continue reading" not in client.get("/?q=Volume+00").get_data(as_text=True)
    finally:
        database.db_manager.close()
