# BookFusion Integration

PageKeeper can send EPUBs from Calibre Desktop or Grimmory to [BookFusion](https://www.bookfusion.com), track your reading position and import highlights. Each feature has its own connection.

## Send an EPUB from Calibre Desktop

Calibre stores your books. PageKeeper reads the catalog, cover thumbnails and
selected EPUBs through Calibre’s built-in Content server. It leaves your Calibre
library untouched. You can track or pair a book without enabling BookFusion.

1. In Calibre Desktop, choose **Connect/share → Start Content server**.
   Keep the computer awake while you browse or download a book.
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
5. Choose **Test connection**, then **Save Settings**. Open **Library Browser**
   and select your library. You can use Calibre search syntax or look up a
   specific book by number, such as `id:8`.
6. To send books, enable BookFusion and save the **Upload API Key** in
   **Settings → BookFusion**. Tick the EPUBs and choose **Review & send**, or
   select one book and choose **Send to BookFusion**.
   This sends the files without adding them to your PageKeeper reading log.

PageKeeper checks the library, book number, UUID and available file metadata
again before downloading. If a book changed, refresh and select the edition again.
The limit is 100 MiB per EPUB. If an upload is interrupted, check
BookFusion before retrying.

### Keep a Calibre book in PageKeeper

In **Library Browser**, select a book and choose **Pair or track**. Check the
cover and author, or open **EPUB details** to see the library and filename.
You can also search for the EPUB in **Add Book**.

- **Track ebook** saves a reading record without audio. To add audio later,
  open the book’s **Overview** and choose **Link** beside Audiobookshelf.
- **Pair with audiobook** queues alignment with the Audiobookshelf recording
  you select. Check the narrator and duration when several versions match.
- Select **Send a copy to BookFusion** to **Send and track** or **Send and pair**.
  PageKeeper sends the same EPUB it saved. If sending fails, **Retry sending
  to BookFusion** uses the saved copy and leaves the pairing in place.

PageKeeper keeps the selected EPUB in `/data/epub_cache`. Calibre can be
offline while you align the book, add audio or sync progress. Include this
directory in your backups. To track your place in BookFusion, [link the reader
edition](#track-an-ebook-or-switch-to-audio). Uploading alone leaves your
reading position untouched.

### Check for a revised EPUB

In **Overview**, choose **Check edition** beside **Calibre EPUB**. PageKeeper
downloads the current EPUB for comparison. This also restores a missing or
damaged copy if Calibre still has the same file.

If the file changed, choose **Keep saved EPUB** or **Replace saved EPUB**.
Replacing it clears the old ebook positions in PageKeeper, unlinks BookFusion
progress and queues fresh alignment if there is audio. Your listening position,
reading history, notes and highlights stay with the book. Confirm the new
edition in **BookFusion progress** before syncing. If the file changes again
during review, PageKeeper asks you to review the new copy.

## Choose what to connect

Open **Settings → BookFusion**, enable the integration and choose **Save Settings**.
You can set up any of these features independently.

| What you want to do | What to connect |
| --- | --- |
| Track reading or switch between reading and listening | **Connect BookFusion** in Reading progress |
| Send EPUBs to your BookFusion library | **Upload API Key** from [BookFusion’s Calibre settings](https://www.bookfusion.com/integrations/calibre) |
| Bring highlights into your PageKeeper journal | **Highlights API Key** from [BookFusion’s Obsidian settings](https://www.bookfusion.com/integrations/obsidian) |

If these actions report that administrator access is required, check
[dashboard access through a reverse proxy](README.md#dashboard-access-through-a-reverse-proxy).

### Send an EPUB from Grimmory

1. In **Settings → Grimmory**, connect your server. With two servers, the defaults are
   **Main Library** and **Additional Library**. Use **Display Label** to name each one.
2. Save the BookFusion upload key. You do not need to install Calibre or KOReader.
3. Open **Library Browser**. With more than one library connected, pick one.
   Search by title, author or filename, or jump to a letter. Switch between
   **Grid** and **List** at any time.
   Tick the EPUBs you want. You can keep ticking across pages and libraries.
4. Choose **Review & send**. Check each title, library and filename before confirming.
   PageKeeper retrieves the selected file from that server. The limit is 100 MiB per EPUB.

To send one book, select it and choose **Send to BookFusion**. To add it to
PageKeeper, choose **Pair or track**. This also works without BookFusion.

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
a book’s progress also removes its BookFusion link. **Read Again** asks to
unlink progress so the old position cannot return on the next sync. None of
these actions resets your place in BookFusion.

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
