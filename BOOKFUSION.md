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

## Choose what to connect

Open **Settings → BookFusion**, enable the integration and choose **Save Settings**.
You can set up any of these features independently.

| What you want to do | What to connect |
| --- | --- |
| Track reading or switch between reading and listening | **Connect BookFusion** in Reading progress |
| Send EPUBs to your BookFusion library | **Upload API Key** from [BookFusion’s Calibre settings](https://www.bookfusion.com/calibre) |
| Bring highlights into your PageKeeper journal | **Highlights API Key** from [BookFusion’s Obsidian settings](https://www.bookfusion.com/obsidian) |

### Send an EPUB from Grimmory

1. In **Settings → Grimmory**, connect your server. With two servers, the defaults are
   **Main Library** and **Additional Library**. Use **Display Label** to name each one.
2. Save the BookFusion upload key. You do not need to install Calibre or KOReader.
3. Open **Library Browser** and pick a library. Search by title, author or filename.
   Select the EPUBs you want. You can keep selecting across pages and libraries.
4. Choose **Review & send**. Check each title, library and filename before confirming.
   PageKeeper retrieves the selected file from that server. The limit is 100 MiB per EPUB.

An identical file shows **Already in BookFusion**. **Retry failed** retries only the
unsuccessful transfers. If an edition has changed, refresh the library and select it
again. Sending a book alone never grants permission to change a reading position.

### Track an ebook or switch to audio

Reading progress is **experimental**. It uses BookFusion’s KOReader-compatible
device sign-in and reader API. You can use PageKeeper directly without running
KOReader. BookFusion can change this API. Try a book whose position you can
restore before using it for your current read.

1. In **Settings → BookFusion**, select **Connect BookFusion**. Keep the tab open
   and enter the code on [BookFusion’s device page](https://www.bookfusion.com/device).
   Approve the connection there. PageKeeper saves the access token encrypted.
2. Open a PageKeeper book that has a local or cached EPUB. For audio handoff,
   pair the matching Audiobookshelf audiobook and let PageKeeper align it with
   the EPUB. You can link the edition while alignment is still running.
3. In the book’s **Overview**, find **BookFusion progress** and select **Link EPUB**.
   Search for the title, choose the same edition you read in BookFusion and confirm.
   An upload or a title match alone cannot establish that two editions are identical.
4. Let your reading app save its position, then choose **Sync Now** in PageKeeper
   or wait for the next scheduled sync. Open the other app after sync finishes.

For an active book, you can also open the dashboard card’s **Actions** menu
and choose **BookFusion** to link the edition or check its progress.

**Ebook only.** PageKeeper records the position locally without requiring audio
or alignment. A new book becomes active after more than 1% progress. Checking
an unchanged position leaves the activity date alone. If you add an audiobook
later, confirm the edition again before syncing audio.

**With audio.** PageKeeper maps the EPUB location to an audio timestamp or maps
the timestamp back to a place in the EPUB. It moves the app that is behind
forward. An intentional rewind can be undone by the next sync. Unlink first
if you want to start over. A precise EPUB location (CFI) gives the best match.
When there is no CFI, PageKeeper estimates from chapter position or percentage.
Differences between editions, introductions and abridgements can affect accuracy.

If sync pauses, check **Overview** for the reason. PageKeeper skips a handoff
when it cannot verify the positions, when the EPUB is missing, ambiguous or
replaced, or when the alignment is unavailable. Check the files and alignment
before relinking. Paused and completed books do not run scheduled handoffs.

**Unlink** stops progress tracking for one book. **Disconnect progress** in
Settings removes all local progress links and the saved reader token. Clearing
a book’s progress also removes its BookFusion link. None of these actions resets
your place in BookFusion.

### Save highlights

Paste the Obsidian connect link or token into **Highlights API Key** and save.
On a linked book, open **Highlights** and choose **Import to Journal** to copy
saved highlights into the local journal. **Re-sync All Highlights** in Settings
refreshes the saved highlights without importing journal entries again.

Turning BookFusion off stops remote sync, uploads and new BookFusion suggestions.
You can still read saved highlights and import them into your journal.

## Acknowledgements

This integration would not exist without the work of the BookFusion team, who
publish open-source plugins for their platform. We studied two of these plugins
to understand BookFusion's upload and highlight protocols.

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

The reader connection uses the [BookFusion device sign-in flow](https://docs.bookfusion.com/docs/KOReader/koreader-link-device)
and the reading position protocol described by [BookBridge](https://github.com/cporcellijr/bookbridge/tree/5021344ba713d675f831eb9c7cbd2b4bdd93164d).
BookFusion’s [KOReader sync guide](https://docs.bookfusion.com/docs/KOReader/koreader-sync)
explains the importance of matching editions. PageKeeper implements its own
client and uses its own EPUB and audio alignment.

## Licenses

| Project | License | Usage |
|---------|---------|-------|
| PageKeeper | [MIT](LICENSE) | This project |
| [BookFusion Calibre Plugin](https://github.com/BookFusion/calibre-plugin) | [GPL v3](https://github.com/BookFusion/calibre-plugin/blob/master/LICENSE) | Referenced for API protocol |
| [BookFusion Obsidian Plugin](https://github.com/BookFusion/obsidian-plugin) | [GPL v3](https://github.com/BookFusion/obsidian-plugin/blob/master/LICENSE) | Referenced for API protocol |
