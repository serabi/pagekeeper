# PageKeeper codebase review

Reviewed the public v0.1.15 release, commit `8bc3e5f`. Its tracked files match `origin/dev` at `1afff89`. Open feature branches and private development history are outside this baseline.

## What to keep

The Flask blueprints, service layer, SQLAlchemy repositories, migrations, and per-platform sync clients already give this application useful boundaries. The book's internal primary key lets a reading history exist independently of any particular provider. The regression suite can exercise real SQLite and the normal service entry points without connecting a reading account. Those are good foundations for incremental work.

The recurring cost is that several layers independently decide what counts as the same book, which rows a user action updates, and what a successful update means. Pulling more small methods out of large files would leave those decisions duplicated. The first cleanup should make each operation write through one owner, with tests that read back what a user would see.

## Priority findings

Locations refer to the reviewed release. AUTO-FIX identifies a correction with a defined outcome. ASK identifies a design or behavior decision. Unless a runtime check is stated, the evidence is a source trace.

| Severity | Class | Location | Trigger, effect, and correction |
|---|---|---|---|
| High | AUTO-FIX | src/blueprints/settings_bp.py:235 | Settings POST persists arbitrary submitted keys into both the database and process environment. Limit writes to declared UI settings and keep internal authentication configuration outside this path. |
| High | AUTO-FIX | src/blueprints/settings_bp.py:114,366 | A connection test can combine a new destination with a saved credential. Bind stored credentials to the configured origin, require explicit credentials for changed destinations, and apply the administrator access boundary to tests. |
| High | AUTO-FIX | src/utils/logging_utils.py:114; src/blueprints/logs.py:137 | HTTP exceptions and debug records can contain token-bearing URLs that flow into dashboard logs. Redact before any handler receives the record and restrict log access. |
| High | AUTO-FIX | scripts/backup_db.sh:17; src/db/models.py:938 | The backup helper copies only the main file of a live WAL database and prints success after a failed copy. Use the SQLite backup API, verify the snapshot opens, and propagate failure. |
| High | AUTO-FIX | src/services/book_intake_service.py:198; src/db/book_repository.py:234 | Attaching audio to an ebook with no ABS ID creates a second book, then tries to find the original by ABS ID using its internal ID. Use the canonical primary key and perform the merge atomically. Test that journal, progress, and KoSync ownership follow the same book. |
| High | AUTO-FIX | src/services/progress_reset_service.py:83 | Reset writes empty dates, then a detached Book restores its old dates. Reproduced against SQLite. The accompanying change writes the dates and conditional status together. |
| High | ASK | src/services/progress_reset_service.py:63; src/sync_manager.py:742 | A sync already in flight can write old progress after reset seeds zero states. Finalize the local state under the sync lock for both immediate and deferred clears. Decide what the UI should promise while waiting. |
| High | AUTO-FIX | src/db/database_service.py:540,690; src/services/migration_service.py:138 | Interrupted JSON migration can commit some books, skip the remainder on restart, and archive the inputs. Make conversion atomic or resumable and tie archival to verified completion. |
| High | AUTO-FIX | src/db/reading_repository.py:129; src/blueprints/bookfusion_bp.py:277 | Bulk import rewrites personal notes with the legacy book-emoji prefix before establishing that they match an imported highlight. Verify provenance before changing a note. |
| High | AUTO-FIX | src/blueprints/bookfusion_bp.py:269,294,315 | Distinct highlights with the same quote and chapter collapse into one. Preserve the source highlight ID for repeat imports. Report individual write failures and keep retry available. |
| High | AUTO-FIX | static/js/reading.js:776,809 | Submitting twice can insert duplicate journal entries. A late save response can clear text typed after submission. Guard the request, preserve later edits, and surface errors in the form. |
| High | ASK | src/sync_manager.py:673; src/sync_clients/hardcover_sync_client.py:171 | Audio-only ABS progress stops before reaching Hardcover when canonical text is unavailable. Separate followers that accept a percentage from followers that need an aligned position. |
| High | AUTO-FIX | src/api/grimmory_client.py:179,215,500 | Warm cache refresh removes and reinserts unchanged identities. Removing the selected file can scan every cached book for a sibling. Index siblings by book or update unchanged identities in place. |
| High | ASK | src/services/suggestion_service.py:453,1001,1329 | Discovery fuzzy-scores every unmapped title against every candidate. Precompute normalized fields, profile a representative library, then narrow comparisons with a match-quality fixture. |
| High | ASK | static/js/reading.js:1107,1318,1482; static/js/hardcover-modal.js:255 | Keyboard users cannot open TBR cards or select several search, list, and edition results. Use native links, buttons, and edition radios. |
| High | ASK | static/js/reading.js:575 | Keyboard activation goes through a pointer-coordinate calculation, selecting the lower half of a star. Expose each supported rating through a keyboard-operable choice. |
| High | ASK | templates/reading.html:177,328; static/js/reading.js:77,1260 | Search and Add Book overlays leave background controls in the tab order. Reuse the existing dialog focus handling and name each dialog. |
| High | AUTO-FIX | templates/index.html:53; templates/reading.html:154,348 | Search, sort, and manual-entry fields lack persistent labels. Associate visible labels with the controls. |

## Additional cleanup

| Severity | Class | Location | Trigger, effect, and correction |
|---|---|---|---|
| Medium | ASK | src/services/kosync_service.py:28; src/db/database_service.py:417 | Two implementations ensure a document exists. One links it and then saves an older detached copy to fill its filename. Consolidate ownership and filename updates into one repository transaction. |
| Medium | ASK | src/services/book_intake_service.py:771; src/services/suggestion_service.py:714,1007 | Detection stores a Grimmory instance, book, and file ID, while intake resolves by instance and filename. Resolve exact IDs first and support unambiguous older records. |
| Medium | ASK | src/blueprints/matching_bp.py:62; src/blueprints/helpers.py:67,190 | Intake takes explicit dependencies but its production callbacks look up a container through Flask. Inject the same resolver and paths into HTTP and background callers. |
| Medium | AUTO-FIX | src/services/migration_service.py:57 | One alignment file referring to a deleted book can roll back other valid rows. Check the required owner before inserting and isolate per-file database failures. |
| Medium | AUTO-FIX | static/js/suggestions.js:259,381 | Upstream IDs are interpolated into inline event attributes. Construct action buttons with DOM APIs and attach listeners directly. |
| Medium | AUTO-FIX | src/api/kosync_auth.py:46; src/api/kosync_server.py:42 | Requests from a reverse proxy that appears as loopback bypass throttling. Apply a limit to that peer or explicitly configure trusted proxy hops. |
| Medium | AUTO-FIX | src/api/hardcover_client.py:1241; src/blueprints/tbr_bp.py:512 | An upstream failure becomes a successful import of zero books. Preserve the distinction between failure and an empty shelf. |
| Medium | AUTO-FIX | src/blueprints/tbr_bp.py:271; static/js/tbr-detail.js:305 | Remove from both deletes the local item even when Hardcover removal fails. Keep the item available for retry and display the remote result. |
| Medium | AUTO-FIX | src/services/reading_date_service.py:217; src/blueprints/reading_bp.py:416 | Pulling corrected dates updates book fields while existing timeline events retain the old dates. Apply one reading-date operation to both. |
| Medium | AUTO-FIX | src/blueprints/tbr_bp.py:100,354 | Starting an ebook-only TBR book can create a Started event with a blank Started field. Use the normal reading transition and one effective date. |
| Medium | AUTO-FIX | src/blueprints/api.py:208; static/js/dashboard.js:382 | A single processing card triggers a full library read every five seconds. Filter pending work by indexed status in the query. |
| Medium | AUTO-FIX | src/sync_manager.py:506; src/services/alignment_service.py:647 | Already-migrated active books still load and validate the full alignment map each cycle. Check the marker before reading the map. |
| Medium | AUTO-FIX | src/blueprints/reading_bp.py:399; src/db/database_service.py:393 | One book detail page loads every sync state and cached Grimmory entry. Query by internal book ID and relevant filenames, preserving ambiguity handling. |
| Medium | ASK | templates/index.html:121,168; src/blueprints/api.py:139 | Dashboard renders duplicate cards across sections and refreshes the entire catalog. Measure a representative library, paginate All Books, and refresh visible IDs. |
| Medium | AUTO-FIX | static/js/logs.js:117,152,282 | Leaving Live Logs open grows both DOM rows and deduplication keys indefinitely. Bound both and update a single connection-error row. |
| Medium | AUTO-FIX | static/css/components.css:30; static/css/variables.css:16 | White button text on the lightest teal gradient stop measures 3.74:1. Adjust the stop to reach 4.5:1 for normal-sized text. |
| Low | ASK | src/blueprints/matching_bp.py:1171,1266,1287 | Batch matching rebuilds intake and discards the conflict reason, reporting a hash failure instead. Use the existing service and its structured result. |
| Low | AUTO-FIX | static/js/hardcover-modal.js:131 | The missing-cover fallback names an absent SVG. Use the existing placeholder and stop repeating failed image requests. |

## Order of work

1. Protect existing libraries and credentials. Tackle backup and restore, settings and connection tests, then book attachment. Give each a regression test against the actual boundary.
2. Make reading actions consistent. Start with Clear Progress, then handle in-flight sync, BookFusion imports, and shared date transitions. Preserve internal book IDs and test old data alongside new imports.
3. Profile the dashboard and catalog refresh against a representative library. Reduce the unnecessary reads before reorganizing modules. Address the keyboard blockers alongside the screens they affect.
4. Reassess file boundaries after the behavior has one owner. Keep pending Libby and solo-reading feature branches separate from the cleanup.

## Coverage and verification

Round one used six independent gpt-6.2-sol reviewers covering architecture, data integrity, security, accessibility, performance, and user workflows. Coordinator checks covered release and branch identity, test isolation, build and backup scripts, and selected implementation paths. The tables consolidate 36 findings (25 AUTO-FIX, 11 ASK). There was no separate feature specification to grade. WordPress, native app, plugin, and agent-memory rubrics did not apply to this release.

The unchanged release passed 1,353 Python tests locally with 2 skipped. The reset regression failed before the repair. Performance findings describe code paths and scaling behavior. Live accounts, populated production data, the Docker image, browser interaction, and assistive technology were outside this pass. The Python suite globally substitutes Markdown and sanitization dependencies in tests/conftest.py, which limits what passing route tests establish about production rendering.
