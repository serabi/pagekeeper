from test_bookfusion_progress import ebook_only, local_edition, reader, services


def test_clear_ebook_progress_skips_audio_and_allows_relink(ebook_only, services, monkeypatch):
    monkeypatch.setenv("REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT", "true")
    book_id = ebook_only.book.id
    manager = ebook_only.manager
    services.position = {"percentage": 45}
    manager.sync_cycle(book_id)
    manager.sync_clients["GrimmoryAudio"] = ebook_only.container.grimmory_audio_sync_client()

    result = manager.clear_progress(book_id)
    assert ebook_only.db.get_book_by_id(book_id).status == "not_started"
    assert ebook_only.db.get_bookfusion_progress_link(book_id) is None
    assert ebook_only.db.get_states_for_book(book_id) == []
    assert result["client_reset_results"] == {}
    assert services.writes == []

    response = ebook_only.web.post(ebook_only.url + "/link", json={"query": "Winter", "id": "73"})
    assert response.status_code == 200
    manager.sync_cycle(book_id)
    assert ebook_only.db.get_state(book_id, "bookfusion").percentage == 0.45
