# BookFusion Integration

Enable [BookFusion](https://www.bookfusion.com) in Settings to send selected EPUBs from Grimmory or Calibre Desktop. You can also sync reading highlights back to PageKeeper.

## Send an EPUB from Calibre Desktop

PageKeeper reads one named library through Calibre’s built-in Content server.
You can use it without Grimmory, KOReader or an audiobook. PageKeeper only
requests the catalog and the EPUB you choose. It never opens Calibre’s database
or starts an automatic upload.

1. In Calibre Desktop, choose **Connect/share → Start Content server**.
   Keep the computer awake and the server running while you browse or send.
2. In PageKeeper, open **Settings → Calibre** and enable **Content server**.
   Enter the base URL reachable from PageKeeper, such as `http://desktop.local:8080`.
   Omit `/opds`. In Docker, `localhost` refers to the container.
3. If the server requires authentication, use a read-only Calibre account.
   Use HTTPS for Basic authentication. Digest also works on a trusted local
   network over HTTP. Use the final address, including any configured URL prefix,
   since PageKeeper skips redirects. Re-enter the password when changing the
   server or username. Clear both credential fields to return to anonymous access.
4. Choose **Find libraries** and select your library. You can also copy the
   `library_id` from its link in the server’s `/opds` catalog. For example,
   `/opds?library_id=Family+Books` means the ID is `Family Books`.
   Use **Display Label** to give the library a shorter name.
5. Choose **Test connection**, then **Save Settings**. Enable BookFusion and
   enter its upload key in **Settings → BookFusion**.
6. Open **Library Browser**, select your library, and browse or
   search with Calibre’s search syntax. Check the Calibre book number in the
   filename to distinguish similar editions. Send only the EPUBs you want.

PageKeeper checks the library, book number, UUID and available file metadata
again before downloading. If a book changed, refresh and select the edition again.
Only EPUBs up to 100 MiB can be sent. If an upload is interrupted, check
BookFusion before retrying.

## Acknowledgements

This integration would not exist without the work of the BookFusion team, who
publish open-source plugins for their platform. We studied two of these plugins
to understand BookFusion's API protocols:

- **[BookFusion Calibre Plugin](https://github.com/BookFusion/calibre-plugin)**
  (GPL v3) — Used as reference for the book upload API, including the three-step
  upload flow, authentication, multipart form encoding, and metadata field names.

- **[BookFusion Obsidian Plugin](https://github.com/BookFusion/obsidian-plugin)**
  (GPL v3) — Used as reference for the highlight sync API, including the sync
  endpoint, cursor-based pagination, and the response data structure.

Thank you to the BookFusion team for making these plugins open source. I love the BookFusion platform and I hope this integration will bring more people to your product! 

## How It Works

PageKeeper contains its own Python implementation of the BookFusion API protocol
in `src/api/bookfusion_client.py`. No code from either plugin is included or
vendored — this is an independent reimplementation built with
Python's `requests` library.

The following technical details were derived from reading the plugin source code:

- **Authentication** — The Calibre upload API uses HTTP Basic Auth (API key as
  the username, empty password). The Obsidian highlight API uses an `X-Token`
  header.
- **Book uploads** — A three-step flow: `POST /uploads/init` with the filename
  and file digest, then a direct upload to BookFusion's servers using pre-signed form parameters,
  then `POST /uploads/finalize` with the storage key, digest, and book metadata.
- **Multipart encoding** — The Calibre API expects multipart form parts with
  only a `Content-Disposition` header (no per-part `Content-Type`), matching the
  format produced by Qt's `QHttpMultiPart`. PageKeeper builds this manually to
  ensure compatibility.
- **File digest** — SHA-256 of the file size (as raw bytes), a null byte, and
  the file content — matching the Calibre plugin's `calculate_digest` method.
- **Metadata** — Book metadata is sent using Rails nested parameter notation
  (e.g. `metadata[title]`, `metadata[author_list][]`).
- **Highlight sync** — Cursor-based pagination over `POST /obsidian-api/sync`,
  yielding pages of type `book` that contain highlight blocks with content,
  chapter headings, and embedded timestamps.

## Future Plans

The BookFusion team is hard at work on integrating KoSync compatibility soon, and later this year, OPDS support. Please follow them at r/bookfusion and give them your support. It's a fantastic product with a great team. 

## Licenses

| Project | License | Usage |
|---------|---------|-------|
| PageKeeper | [MIT](LICENSE) | This project |
| [BookFusion Calibre Plugin](https://github.com/BookFusion/calibre-plugin) | [GPL v3](https://github.com/BookFusion/calibre-plugin/blob/master/LICENSE) | Referenced for API protocol |
| [BookFusion Obsidian Plugin](https://github.com/BookFusion/obsidian-plugin) | [GPL v3](https://github.com/BookFusion/obsidian-plugin/blob/master/LICENSE) | Referenced for API protocol |
