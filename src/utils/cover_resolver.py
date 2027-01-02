"""Cover URL resolution waterfall for book display."""


def storyteller_cover_url(book_uuid):
    return f"/covers/storyteller-{book_uuid}.jpg"


def resolve_placeholder_logo(book, book_type, grimmory_meta):
    """Determine the placeholder logo based on a book's primary source."""
    if (book.abs_id or "").startswith("bf-"):
        return "/static/bookfusion-logo.svg"
    elif book_type == "ebook-only" and grimmory_meta:
        return "/static/grimmory.png"
    elif book_type == "ebook-only" and getattr(book, "storyteller_uuid", None):
        return "/static/Storyteller_Logo.png"
    elif book.abs_id:
        return "/static/audiobookshelf.png"
    return None


def resolve_book_covers(book, book_type, grimmory_meta=None, hardcover_details=None):
    """Resolve cover URLs for a book using the priority waterfall.

    Priority chain:
        custom_cover_url -> Grimmory cover -> KoSync cover -> Hardcover cover -> Storyteller cover

    When no custom cover is set and an ABS cover is available, the ABS cover
    becomes the primary ``cover_url`` and the best non-ABS source becomes
    ``fallback_cover_url``.

    Returns dict with 'cover_url', 'custom_cover_url', 'abs_cover_url',
    'fallback_cover_url', 'placeholder_logo'.
    """
    custom_cover_url = book.custom_cover_url or None
    abs_cover_url = None
    if book.abs_id and book_type != "ebook-only" and not book.abs_id.startswith("bf-"):
        abs_cover_url = f"/api/cover-proxy/{book.abs_id}"

    # Cover URL -- preserve custom override, otherwise walk the waterfall.
    cover_url = custom_cover_url
    fallback_cover_url = None

    # Grimmory cover (authenticated proxy, always available if metadata exists)
    if not cover_url and grimmory_meta:
        bl_id = (grimmory_meta.raw_metadata_dict or {}).get("id")
        if bl_id:
            from src.utils.grimmory_labels import grimmory_cover_proxy_prefix

            prefix = grimmory_cover_proxy_prefix(grimmory_meta.server_id)
            cover_url = f"{prefix}/{bl_id}"

    if not cover_url and book.kosync_doc_id:
        cover_url = f"/covers/{book.kosync_doc_id}.jpg"

    # Hardcover cover fallback
    if not cover_url and hardcover_details:
        cover_url = hardcover_details.hardcover_cover_url

    if not cover_url and isinstance(getattr(book, "storyteller_uuid", None), str) and book.storyteller_uuid:
        cover_url = storyteller_cover_url(book.storyteller_uuid)

    non_abs_cover_url = cover_url
    if not custom_cover_url and abs_cover_url:
        fallback_cover_url = non_abs_cover_url if non_abs_cover_url != abs_cover_url else None
        cover_url = abs_cover_url
    elif custom_cover_url:
        fallback_cover_url = None

    return {
        "cover_url": cover_url,
        "custom_cover_url": custom_cover_url,
        "abs_cover_url": abs_cover_url,
        "fallback_cover_url": fallback_cover_url,
        "placeholder_logo": resolve_placeholder_logo(book, book_type, grimmory_meta),
    }
