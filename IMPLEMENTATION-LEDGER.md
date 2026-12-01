# Codebase review implementation ledger

The numbers follow the order of [CODEBASE-REVIEW.md](CODEBASE-REVIEW.md). The implementation and regression commits run from `1afff89..6fa8d64` on `fix/clear-progress-dates`. The review file was preserved in the worktree.

| # | Finding | Status | Implementation and evidence |
|---:|---|---|---|
| 1 | Settings allowlist | Implemented | `9082f3a` restricts settings writes to the controls in the UI. A settings route test submits an internal key and verifies the existing value is preserved. |
| 2 | Connection credentials and access | Implemented | `9082f3a`, `35a8fa9` require explicit credentials for a new origin, disable test redirects, and gate privileged requests. Direct private access works and authenticated proxies can opt in. Tests cover saved and explicit credentials, proxy trust, and cross-site rejection. |
| 3 | Secret redaction and log access | Implemented | `9082f3a`, `08d230c` redact messages and tracebacks before handlers receive them, redact historical logs on read, and apply the dashboard access guard. A synthetic test inspects both a handler record and a historical log response. |
| 4 | Live SQLite backup | Implemented | `73cf164`, `65fc8d5` use SQLite's backup API and verify the completed file before publication. The fixture verifies committed WAL data, absence of temporary sidecars, and nonzero exit on failure. |
| 5 | Attaching audio to an ebook without an ABS ID | Implemented | `3808f2f`, `224e0bc` preserve the canonical row in a repository transaction using the internal book ID. The SQLite route test verifies the same book, state, journal and KoSync document after attachment. |
| 6 | Dates restored after clear | Implemented | `ef5bd20`, `03bcef5` clear dates, switch status, and seed zero states in one local transaction. SQLite tests verify both dates, alignment-dependent status, and zero progress. |
| 7 | Concurrent clear and sync | Implemented | `f471cd1`, `224e0bc` finalize queued clears while holding the sync lock. The UI acknowledges a queued clear. A controlled in-flight writer test verifies the queued zero reset wins. |
| 8 | Resuming a partial legacy import | Implemented | `3808f2f`, `604cdf7`, `224e0bc` fill missing mappings, states and cache entries, then archive the source files after commit. The fixture starts with a partially imported library and verifies recovery, preservation of the live data, and archival. |
| 9 | Legacy BookFusion note provenance | Implemented | `70aea46` adopts a uniquely identified legacy highlight. An emoji-prefixed note also has to match the cached highlight timestamp. SQLite verifies preservation of a personal note and adoption of a verified legacy note. |
| 10 | Distinct BookFusion highlight IDs and retries | Implemented | `70aea46`, `463fbee` persist source IDs, keep distinct IDs even when quote and chapter match, and return a per-item failure result. A SQLite test forces one item to fail and retries without duplicating the successful import. |
| 11 | Journal duplicate submission and stale responses | Implemented | `b68f850` locks the submit action for the in-flight request, preserves later edits, and shows errors in the form. The browser recorded a single POST and retained the later draft. |
| 12 | Audio-only percentage sync | Implemented | `f471cd1`, `224e0bc` pass raw percentage to a percentage-capable follower when source text is unavailable. The SQLite test verifies Hardcover gets 48%, the position-only follower is skipped, and the expected states persist. |
| 13 | Warm Grimmory cache updates | Implemented | `604cdf7` skips indexing unchanged entries and indexes sibling files by book. Cache tests cover identical and alternate file identities. A synthetic profile measures warm updates across 5,000 editions. |
| 14 | Suggestion scoring cost and ranking quality | Implemented | `604cdf7`, `224e0bc` cache normalized values and apply an upper bound before the existing exact scorer. Parity fixtures cover title, author, substring, series penalties, priorities, and missing data. The larger profile compared the top six per source against the baseline. |
| 15 | Keyboard access to cards and results | Implemented | `b68f850` uses TBR links, native buttons for search and list actions, and Hardcover edition radios. In the browser, Enter added a TBR result and an arrow key changed the selected Hardcover edition and its styled state. |
| 16 | Keyboard-accessible half-star ratings | Implemented | `b68f850` exposes a native select for no rating and every half-star increment. The browser verified the exposed options and saved and reloaded 0.5 via the native select. |
| 17 | Search and Add Book modal focus | Implemented | `b68f850` makes both named dialogs modal. Browser checks confirmed entry focus, background inertness, Escape dismissal, and restoration in the exercised flows. |
| 18 | Persistent form labels | Implemented | `b33adc5`, `b68f850`, `77cda9d` associate visible labels with search, sort, order and manual-entry fields. Browser inspection covered dashboard and reading controls. |
| 19 | Single KoSync ensure operation | Implemented | `3808f2f` uses one upsert to claim the owner and fill a missing filename while preserving a different existing owner. KoSync and attachment regressions run on SQLite. |
| 20 | Exact Grimmory edition and legacy lookups | Implemented | `604cdf7`, `8d64242` resolve the instance, book and file before reading. Legacy filenames are accepted when they identify one edition in scope. Tests cover duplicate names, older primary-download endpoints, and rejection of a different local edition when the exact download fails. |
| 21 | Shared resolver outside Flask | Implemented | `604cdf7`, `8d64242` inject the container and directories into the same resolver for HTTP and background work. A resolver test uses explicit paths and a fixture client outside Flask. |
| 22 | Alignment migration with missing owner | Implemented | `3808f2f`, `224e0bc` check the canonical owner and use a savepoint for each file. The SQLite test covers valid, corrupt, and deleted-owner files in one run. |
| 23 | Suggestion action bindings | Implemented | `b68f850` creates action buttons with DOM APIs and binds listeners without interpolating upstream IDs into event attributes. Verified by source inspection and JS syntax checks. |
| 24 | Rate limiting for loopback KoSync peers | Implemented | `9082f3a`, `08d230c` apply the rate limiter to the actual request peer, including loopback. A loopback test verifies the denial response on both auth and protected progress routes. |
| 25 | Want to Read failure versus an empty shelf | Implemented | `70aea46`, `6fa8d64` keep a failed Hardcover query distinct from a valid empty shelf. A test exercises the actual client parser and route with fixture responses. |
| 26 | Remove from both and remote failure | Implemented | `70aea46`, `224e0bc` delete the local TBR item only after confirmed remote removal when both are requested. A SQLite route test retries a failure and verifies the row disappears only on success. |
| 27 | Corrected reading dates and timeline | Implemented | `70aea46`, `224e0bc` update the book date and its most recent matching event together. A SQLite regression checks the corrected reread and preservation of the older event. |
| 28 | Starting an ebook-only TBR item | Implemented | `70aea46`, `224e0bc` use the regular reading transition and its effective start date. A SQLite route test checks the stored date, timeline event and TBR removal. |
| 29 | Pending-state polling | Implemented | `b33adc5` queries indexed pending, processing and retry statuses and bulk-fetches only their jobs. Source and regression checks cover scoped dashboard reads. |
| 30 | Alignment marker checked before map load | Implemented | `f471cd1`, `08d230c` avoid loading the alignment for already-managed books in the migration check. A sync test asserts the map loader is skipped. |
| 31 | Scoped book detail reads | Implemented | `b33adc5`, `77cda9d` read states by internal ID and Grimmory rows by relevant filenames. The fixture verifies Unicode case matching and preservation of ambiguity across sources. |
| 32 | Dashboard duplicate cards and full refresh | Implemented | `b33adc5`, `77cda9d`, `224e0bc` paginate in groups of 36, render each card once, and scope status refresh to visible IDs. A 40-book fixture, two browser viewport checks, and a 7,500-book repository profile cover the change. |
| 33 | Live Logs growth and repeated errors | Implemented | `b68f850` caps the displayed rows and deduplication keys and updates one connection-error row. Browser inputs of 1,250 rows and two disconnects produced 1,000 rows, 1,000 keys and one error row. |
| 34 | Teal button contrast | Implemented | `b68f850` changes the lightest primary gradient stop to `#0F766E`, giving white text a minimum contrast of approximately 5.47:1 across the two stops. |
| 35 | Batch matching and conflict reporting | Implemented | `604cdf7`, `6fa8d64` reuse one intake service, retain failed queue items, and surface the returned error. A route test verifies the original conflict reaches the user and the item remains available for retry. |
| 36 | Hardcover missing-cover fallback | Implemented | `b68f850` uses the existing Hardcover SVG and a one-time fallback. The browser showed one missing-cover request and loaded the fallback. |

## Synthetic performance profile

| Check | Baseline | Cleanup |
|---|---:|---:|
| Suggestions for 125 sources against 2,400 candidates | 7.234 s | 1.306 s, identical top six for all 125 sources |
| Warm Grimmory updates across 5,000 editions | 0.455 s | 0.002 s |
| Median dashboard repository materialization | 0.3225 s for 7,500 books and 30,000 states | 0.0029 s for 36 books and 144 states |

Timings came from local synthetic fixtures. The dashboard comparison measures repository materialization. The app still loads ABS metadata through its existing integration cache, and the dashboard can schedule its existing background completion pass.

## Verification

- The pinned Python environment reported `1373 passed, 2 skipped, 16 warnings, 10 subtests passed`. The two skips are the existing tri-link integration tests.
- Ruff, Node syntax checks for all changed JavaScript, backup shell syntax, and Git whitespace checks passed.
- An isolated SQLite upgrade from Alembic `bb9c0d1e2f3` to `41f77ad752da` preserved an existing journal note, installed the unique source-ID index, and passed `PRAGMA quick_check`.
- Browser checks used a local Flask app and synthetic SQLite at 390 px and 1280 px. They covered dashboard pagination and layout, the reading and Add Book dialog focus flows, TBR result activation, the native rating control, the journal response race, Hardcover edition radios and cover fallback, and the Live Logs cap. Upstream browser inputs were fixture data. The Python test suite uses existing Markdown and sanitizer stubs. Live providers, production data, the Docker image, and screen-reader interaction were outside this verification.
