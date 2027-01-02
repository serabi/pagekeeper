# PageKeeper — Full Installation Guide

This guide walks you through installing, configuring, and running PageKeeper from scratch.

---

## Table of Contents

- [Prerequisites](#prerequisites)
- [1. Download and Configure](#1-download-and-configure)
- [2. First Launch](#2-first-launch)
- [3. Core Configuration (Settings Page)](#3-core-configuration-settings-page)
- [4. Integration Setup](#4-integration-setup)
  - [Audiobookshelf](#audiobookshelf)
  - [KOReader (KoSync)](#koreader-kosync)
  - [Storyteller](#storyteller)
  - [Calibre Desktop](#calibre-desktop)
  - [Grimmory](#grimmory)
  - [Hardcover](#hardcover)
  - [BookFusion](#bookfusion)
- [5. Cross-Format Sync (Alignment)](#5-cross-format-sync-alignment)
  - [Ebook Sources](#ebook-sources)
  - [Whisper Transcription](#whisper-transcription)
  - [GPU Acceleration](#gpu-acceleration)
  - [Storyteller Alignment](#storyteller-alignment)
- [6. Split-Port Mode (Exposing KoSync)](#6-split-port-mode-exposing-kosync)
- [7. Environment Variable Reference](#7-environment-variable-reference)
- [8. Volume Reference](#8-volume-reference)
- [9. Updating](#9-updating)
- [10. Troubleshooting](#10-troubleshooting)
- [11. Local Development (Non-Docker)](#11-local-development-non-docker)

---

## Prerequisites

- **Docker** and **Docker Compose** (v2+) (or similar - I personally use OrbStack on a Mac Mini as my main Docker setup)
- A machine on your local network (Linux, macOS, or Windows with WSL2)
- (Optional) An NVIDIA GPU with [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) for Whisper acceleration (**note:** I do not currently have access to an NVIDIA GPU, so I cannot test this feature thoroughly. If you test it and run into bugs, please let me know!)

> **Security note:** PageKeeper's dashboard currently has no built-in authentication. Do not expose port 4477 to the internet. See [Split-Port Mode](#6-split-port-mode-exposing-kosync) if you need to expose the KoSync API. Settings changes, connection tests, logs, Library Browser, Calibre pairing and BookFusion actions require dashboard administrator access. If you put the dashboard behind a reverse proxy, restrict access to administrators at the proxy before setting `PAGEKEEPER_TRUST_DASHBOARD_PROXY=true`.

---

## 1. Download and Configure

Create a directory for PageKeeper and download the example compose file:

```bash
mkdir pagekeeper && cd pagekeeper
mkdir data
curl -fsSL https://raw.githubusercontent.com/serabi/pagekeeper/main/docker-compose.example.yml -o docker-compose.yml
```

Compose creates a private project network automatically. On Linux, make sure UID 1000 can write to `./data`.

Here is the minimal configuration:

```yaml
services:
  pagekeeper:
    image: ghcr.io/serabi/pagekeeper:latest
    container_name: pagekeeper
    restart: unless-stopped
    environment:
      - TZ=America/New_York      # Your timezone
    volumes:
      - ./data:/data             # Database, cache, logs (required)
    ports:
      - "4477:4477"              # Web dashboard
```

And here is a full-featured configuration with all optional volumes and settings:

```yaml
services:
  pagekeeper:
    image: ghcr.io/serabi/pagekeeper:latest
    # To pin a specific version:
    # image: ghcr.io/serabi/pagekeeper:0.1.20
    container_name: pagekeeper
    restart: unless-stopped

    environment:
      - TZ=America/New_York
      # - LOG_LEVEL=INFO           # DEBUG, INFO, WARNING, ERROR
      # - KOSYNC_PORT=5758         # Enable split-port mode

    volumes:
      # === REQUIRED ===
      - ./data:/data                              # App data (database, cache, logs)

      # === OPTIONAL — Ebook Sources ===
      # For local EPUBs. Calibre Desktop and Grimmory can supply them over HTTP.
      # - /path/to/ebooks:/books:ro

      # === OPTIONAL — Storyteller ===
      # Optional watched folder. Leave unmounted for direct uploads.
      # - /path/to/storyteller/import:/storyteller-import
      # Optional legacy v2 timing files. Leave unmounted for v3.
      # - /path/to/storyteller/processing:/storyteller-data:ro

    ports:
      - "4477:4477"                # Dashboard — LAN only, do NOT forward
      # - "5758:5758"              # KoSync API — enable with KOSYNC_PORT

    # === OPTIONAL — GPU Support ===
    # deploy:
    #   resources:
    #     reservations:
    #       devices:
    #         - driver: nvidia
    #           count: 1
    #           capabilities: [gpu]
```

Available image tags are listed on the [packages page](https://github.com/serabi/pagekeeper/pkgs/container/pagekeeper).

---

## 2. First Launch

```bash
docker compose up -d
```

PageKeeper will:
1. Run database migrations automatically via Alembic
2. Start the web server on port 4477
3. Start the background sync daemon

Open `http://<your-server-ip>:4477` in your browser. You should see the dashboard. All further configuration is done from the **Settings** page in the web UI.

### Verifying the container is running

```bash
docker compose logs -f          # Watch logs in real time
docker compose ps               # Check container status
curl -fsS http://localhost:4477/readyz   # Checks database readiness
```

---

## 3. Core Configuration (Settings Page)

Navigate to **Settings** (`http://your-server:4477/settings`) to configure everything. Settings are saved to the database and persist across restarts — you don't need to set environment variables for most things.

### General Settings

| Setting | Description | Default |
|---|---|---|
| **Sync Period** | Minutes between full sync sweeps | `5` |
| **Pairing Suggestions** | Auto-suggest audiobook/ebook pairings | Off |
| **Instant Sync** | Real-time sync via ABS Socket.IO | On |

### Sync Sensitivity

These control how much a position must change before PageKeeper pushes an update:

| Setting | Env Var | Default |
|---|---|---|
| ABS position delta | `SYNC_DELTA_ABS_SECONDS` | `60` seconds |
| KoSync position delta | `SYNC_DELTA_KOSYNC_PERCENT` | `0.5`% |
| Cross-client delta | `SYNC_DELTA_BETWEEN_CLIENTS_PERCENT` | `0.5`% |
| KoSync word delta | `SYNC_DELTA_KOSYNC_WORDS` | `400` words |

---

## 4. Integration Setup

Each integration is configured from the Settings page. None are required — use as many or as few as you like.

### Audiobookshelf

Your main audiobook server. Configure in **Settings > Audiobookshelf**:

| Field | Description |
|---|---|
| **Server URL** | e.g. `http://audiobookshelf:13378` |
| **API Key** | Generate from ABS > Settings > Users > your user |
| **Library IDs** | Comma-separated ABS library IDs to monitor (leave blank for all) |
| **Collection Name** | ABS collection for synced books (default: `Synced with KOReader`) |

Click **Test** to verify connectivity.

### KOReader (KoSync)

PageKeeper includes a full KoSync-compatible server for syncing e-reader progress.

Configure in **Settings > KoSync**:

| Field | Description |
|---|---|
| **Username** | KoSync username (used in KOReader) |
| **Password** | KoSync password/key |
| **Hash Method** | `content` (default) — how KOReader identifies books |

Then in KOReader on your e-reader:
1. Go to **Settings > Cloud storage > Progress sync**
2. Choose **Custom sync server**
3. Enter `http://<pagekeeper-ip>:4477` (or the split-port URL — see [Section 6](#6-split-port-mode-exposing-kosync))
4. Enter the same username and password

### Storyteller

PageKeeper syncs progress in both directions with Storyteller. It detects the server version automatically. On v3, it uses reading positions from the ebook, read-aloud and audiobook editions. On v2, it uses the older position format.

In **Settings > Storyteller**, enable Storyteller, enter the server URL and credentials, then test the connection. Use a server address PageKeeper can reach, including any URL prefix. For v3, leave both directories blank for the standard setup.

| Field | Description |
|---|---|
| **API URL** | Server root, such as `http://storyteller:8001` |
| **Username or email** | Storyteller account with permission to read books |
| **Password** | Storyteller password |
| **Import Directory** | Optional shared folder watched by Storyteller. Leave blank for direct uploads. |
| **Assets Directory** | Optional v2 directory containing the `assets` folder. Leave blank for v3. |
| **Force Storyteller (skip Whisper)** | Require Storyteller alignment for audiobook and EPUB pairs. Unlinked pairs upload automatically. |

**To link a book**, choose its Storyteller edition when matching or edit the Storyteller link on an existing entry. Pick the edition that matches your audio and text. When you pair an Audiobookshelf item with Storyteller and leave the ebook blank, PageKeeper saves a local copy of the original EPUB if available. A pair with only audio can sync playback directly. You can also track a Storyteller edition on its own.

**To request alignment**, select **Use Storyteller for alignment** when matching an audiobook and an EPUB. PageKeeper uses the chosen edition if you selected one. Otherwise it sends the EPUB and audio files to Storyteller. Allow book creation for uploads and book processing to start alignment. See [Storyteller Alignment](#storyteller-alignment) for progress and recovery.

**Optional watched folder.** Give PageKeeper write access to the directory used by a Storyteller watch rule, then set **Import Directory** to the mount path inside PageKeeper. Use unique titles that match the EPUB metadata. Link existing books by edition to avoid ambiguity. If the mount does not relay filesystem events, run a library scan in Storyteller or use direct uploads for new submissions.

### Calibre Desktop

In Calibre, choose **Connect/share → Start Content server**. In PageKeeper,
open **Settings → Calibre**, enable **Content server** and enter its address
without `/opds`. Choose **Find libraries**, select your library, test the
connection and save. The address must be reachable from the PageKeeper container.

Open **Library Browser** to choose an EPUB. PageKeeper keeps a copy when you
track it or pair it with an audiobook. BookFusion is optional.
See [Calibre setup, sending and edition changes](BOOKFUSION.md#send-an-epub-from-calibre-desktop).

### Grimmory

An ebook library manager. PageKeeper can fetch ebook metadata and files through Grimmory's API, removing the need for a direct volume mount.

To read on a Kobo, follow the [Kobo setup](KOBO.md).

Configure in **Settings > Grimmory**:

| Field | Description |
|---|---|
| **Server URL** | e.g. `http://grimmory:5000` |
| **Username** | Grimmory login |
| **Password** | Grimmory password |
| **Library ID** | Target library ID in Grimmory |
| **Shelf Name** | Shelf to use for tracking (default: `Kobo`) |
| **Display Label** | Optional name for each connection. Two connections default to Main Library and Additional Library. |

### Hardcover

A social book tracking service. PageKeeper syncs reading status and progress bidirectionally with Hardcover, and can push journal notes.

Configure in **Settings > Hardcover**:

| Field | Description |
|---|---|
| **API Token** | Your Hardcover API bearer token |

### BookFusion

Enable **Settings → BookFusion** and save. Each feature has its own connection.

| Feature | Setup |
|---|---|
| **Reading progress** (experimental) | Choose **Connect BookFusion** and approve the device code. In a book’s **Overview**, choose **Link EPUB** and confirm the matching edition. |
| **Highlights API Key** | Paste the connect link or token from [BookFusion’s Obsidian settings](https://www.bookfusion.com/integrations/obsidian) to sync highlights. |
| **Upload API Key** | Use the key from [BookFusion’s Calibre settings](https://www.bookfusion.com/integrations/calibre) to send selected EPUBs from **Library Browser**. |

PageKeeper can track a local EPUB on its own. With an aligned Audiobookshelf
pair, **Sync Now** or a scheduled sync can advance whichever app is behind.
See [BookFusion setup and limitations](BOOKFUSION.md) before your first handoff.

---

## 5. Cross-Format Sync (Alignment)

The cross-format sync aligns your position between audiobooks and ebooks. This process requires an **alignment map** — a lookup table that converts between audio timestamps and ebook character positions.

### Ebook Sources

PageKeeper can get the EPUB for alignment from any of these sources.

1. **Grimmory** — PageKeeper fetches EPUBs through the Grimmory API. No volume mount needed. Just configure the Grimmory integration.

2. **Calibre Desktop** supplies the EPUB you select through its Content server.
   Once PageKeeper saves it, the desktop can be offline during alignment.

3. **Mount a volume** by pointing `/books` at your EPUB directory.
   ```yaml
   volumes:
     - /path/to/your/ebooks:/books:ro
   ```

### Whisper Transcription

When Storyteller native alignment and SMIL data aren't available, PageKeeper falls back to transcribing a segment of the audiobook using Whisper, then fuzzy-matching it against the EPUB text.

Transcription runs on your own server. In the **Transcription** settings, choose **Test with audio sample** to try it with one second of silence. The model may download on first use.

The dashboard book card shows which phase is running. If processing stops, open the card menu and choose **Retry Transcription**. PageKeeper reuses verified completed parts. Older jobs without a usable checkpoint start from the beginning. To stop a running job and keep the book, choose **Cancel transcription**.

Local model settings:

| Setting | Env Var | Default | Description |
|---|---|---|---|
| **Model** | `WHISPER_MODEL` | `tiny` | Whisper model size: `tiny`, `base`, `small`, `medium`, `large` |
| **Device** | `WHISPER_DEVICE` | `auto` | `auto`, `cpu`, or `cuda` |
| **Compute Type** | `WHISPER_COMPUTE_TYPE` | `auto` | `auto`, `int8`, `float16`, `float32` |
| **CPU workers** (environment only) | `WHISPER_CPU_WORKERS` | `auto` | For `tiny` on CPU int8, use `1` for serial processing or cap parallel processing at `2` or `4` workers. |

Larger models are more accurate but slower and use more memory:

| Model | Size | Speed | VRAM |
|---|---|---|---|
| `tiny` | 39 MB | Fastest | < 1 GB |
| `base` | 74 MB | Fast | ~ 1 GB |
| `small` | 244 MB | Moderate | ~ 2 GB |
| `medium` | 769 MB | Slow | ~ 5 GB |
| `large` | 1550 MB | Slowest | ~ 10 GB |

### GPU Acceleration

To use an NVIDIA GPU for Whisper transcription:

1. Install [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) on your host

2. Uncomment the GPU section in your `docker-compose.yml`:
   ```yaml
   deploy:
     resources:
       reservations:
         devices:
           - driver: nvidia
             count: 1
             capabilities: [gpu]
   ```

3. Set the device to `cuda` in Settings, or let `auto` detect it.

> **Note:** The published Docker image does not include NVIDIA CUDA libraries. For GPU support, you'll need to build the image yourself with `docker build --build-arg INSTALL_GPU=true -t ghcr.io/serabi/pagekeeper:latest .` (adds ~800 MB).

### Storyteller Alignment

For a linked book, PageKeeper reads the chapter text and sentence timing from Storyteller v3 over the API. It checks these against the local ebook and audiobook before saving the alignment. The audio stays on Storyteller during this step. For v2 word timing, mount the processing directory read-only and set **Assets Directory** to the path containing `assets/`.

While Storyteller processes a book, PageKeeper checks its status without using up transcription retries. It waits up to 12 hours by default. If the job fails, check the book’s files, permissions and processing status in Storyteller. Link the imported edition if needed, then retry in PageKeeper.

If Storyteller timing is unavailable, PageKeeper normally checks the EPUB for embedded SMIL timing and then tries Whisper. With **Force Storyteller** enabled, the job stops for review instead.

---

## 6. Split-Port Mode (Exposing KoSync)

By default, PageKeeper serves everything on port 4477. If you want to expose the KoSync sync API to the internet (so your e-reader can sync from anywhere), use split-port mode to separate the sync endpoint from the dashboard.

### Setup

1. Set the `KOSYNC_PORT` environment variable:
   ```yaml
   environment:
     - KOSYNC_PORT=5758
   ports:
     - "4477:4477"    # Dashboard — LAN only, do NOT forward
     - "5758:5758"    # Sync API — safe to expose with TLS
   ```

2. Set up a reverse proxy (nginx, Caddy, Traefik) with TLS in front of the sync port. **KoSync credentials travel in HTTP headers — without TLS they are sent in plaintext.**

3. In PageKeeper Settings > KoSync, enter your **Public URL** (e.g. `https://sync.example.com`)

4. In KOReader, point the custom sync server at your public URL

### Exposed Paths

Only these paths need to be forwarded through your reverse proxy:

| Method | Path | Purpose |
|---|---|---|
| GET | `/healthcheck` | Connectivity check (no auth) |
| GET | `/users/auth` | Authenticate KOReader |
| POST | `/users/create` | KOReader registration |
| POST | `/users/login` | KOReader login |
| GET | `/syncs/progress/<document>` | Retrieve reading position |
| PUT | `/syncs/progress` | Update reading position |

All paths are also available under the `/koreader/` prefix.

### Example Caddy Configuration

```
sync.example.com {
    reverse_proxy localhost:5758
}
```

### Example nginx Configuration

```nginx
server {
    listen 443 ssl;
    server_name sync.example.com;

    ssl_certificate     /path/to/cert.pem;
    ssl_certificate_key /path/to/key.pem;

    location / {
        proxy_pass http://localhost:5758;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## 7. Environment Variable Reference

All settings are configurable from the web UI and persist in the database. Environment variables are **optional overrides** — if set, they take precedence over database values.

### Core

| Variable | Default | Description |
|---|---|---|
| `TZ` | `America/New_York` | Container timezone |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `DATA_DIR` | `/data` | Data directory inside the container |
| `BOOKS_DIR` | `/books` | Ebook directory inside the container |
| `KOSYNC_PORT` | (none) | Enable split-port mode on this port |

### Audiobookshelf

| Variable | Default | Description |
|---|---|---|
| `ABS_SERVER` | (none) | Audiobookshelf server URL |
| `ABS_KEY` | (none) | ABS API key |
| `ABS_ENABLED` | `true` | Enable ABS integration |
| `ABS_LIBRARY_IDS` | (none) | Comma-separated library IDs to monitor |
| `ABS_COLLECTION_NAME` | `Synced with KOReader` | ABS collection name |
| `ABS_PROGRESS_OFFSET_SECONDS` | `0` | Offset applied to ABS progress |
| `ABS_SOCKET_ENABLED` | `true` | Enable Socket.IO listener |
| `INSTANT_SYNC_ENABLED` | `true` | Enable real-time sync |

### KoSync

| Variable | Default | Description |
|---|---|---|
| `KOSYNC_ENABLED` | `false` | Enable KoSync server |
| `KOSYNC_USER` | (none) | KoSync username |
| `KOSYNC_KEY` | (none) | KoSync password |
| `KOSYNC_PUBLIC_URL` | (none) | Public URL for KoSync |
| `KOSYNC_HASH_METHOD` | `content` | Book identification method |

### Storyteller

| Variable | Default | Description |
|---|---|---|
| `STORYTELLER_ENABLED` | `false` | Enable Storyteller integration |
| `STORYTELLER_API_URL` | (none) | Storyteller server URL |
| `STORYTELLER_USER` | (none) | Storyteller username or email |
| `STORYTELLER_PASSWORD` | (none) | Storyteller password |
| `STORYTELLER_IMPORT_DIR` | (none) | Optional watched folder for submissions |
| `STORYTELLER_ASSETS_DIR` | (none) | Optional v2 directory containing the assets folder |
| `STORYTELLER_FORCE_MODE` | `false` | Require Storyteller alignment for audiobook and EPUB pairs |
| `STORYTELLER_IMPORT_DETECT_TIMEOUT` | `120` | Seconds to wait initially for a watched folder import |
| `STORYTELLER_MAX_WAIT_HOURS` | `12` | Maximum time to wait for Storyteller processing |

### Grimmory

| Variable | Default | Description |
|---|---|---|
| `GRIMMORY_ENABLED` | `false` | Enable Grimmory integration |
| `GRIMMORY_SERVER` | (none) | Grimmory server URL |
| `GRIMMORY_USER` | (none) | Grimmory username |
| `GRIMMORY_PASSWORD` | (none) | Grimmory password |
| `GRIMMORY_LIBRARY_ID` | (none) | Target library ID |
| `GRIMMORY_SHELF_NAME` | `Kobo` | Shelf name for tracking |
| `GRIMMORY_LABEL` | (none) | Display name for the main library |
| `GRIMMORY_2_LABEL` | (none) | Display name for the additional library |

### Calibre Desktop

| Variable | Default | Description |
|---|---|---|
| `CALIBRE_ENABLED` | `false` | Enable the Calibre Content server connection |
| `CALIBRE_URL` | (none) | Base URL, including any configured prefix |
| `CALIBRE_LIBRARY` | (none) | Library ID from the OPDS catalog |
| `CALIBRE_LABEL` | Library ID | Display name in PageKeeper |
| `CALIBRE_USERNAME` | (none) | Optional read-only account |
| `CALIBRE_PASSWORD` | (none) | Password for that account |

### Hardcover

| Variable | Default | Description |
|---|---|---|
| `HARDCOVER_ENABLED` | `false` | Enable Hardcover sync |
| `HARDCOVER_TOKEN` | (none) | Hardcover API token |

### BookFusion

| Variable | Default | Description |
|---|---|---|
| `BOOKFUSION_ENABLED` | `false` | Enable BookFusion integration |
| `BOOKFUSION_API_KEY` | (none) | Obsidian highlights token |
| `BOOKFUSION_UPLOAD_API_KEY` | (none) | Calibre upload key |
| `BOOKFUSION_CLIENT_ID` | `koreader` | Device authorization client ID for experimental reading progress |

### Whisper / Transcription

| Variable | Default | Description |
|---|---|---|
| `WHISPER_MODEL` | `tiny` | Whisper model size |
| `WHISPER_DEVICE` | `auto` | `auto`, `cpu`, or `cuda` |
| `WHISPER_COMPUTE_TYPE` | `auto` | Compute precision |
| `WHISPER_CPU_WORKERS` | `auto` | Maximum concurrent chunks for `tiny` CPU int8. Accepts `auto`, `1`, `2` or `4`. |

### Sync Tuning

| Variable | Default | Description |
|---|---|---|
| `SYNC_PERIOD_MINS` | `5` | Minutes between full sync sweeps |
| `SYNC_DELTA_ABS_SECONDS` | `60` | Min ABS position change to trigger sync |
| `SYNC_DELTA_KOSYNC_PERCENT` | `0.5` | Min KoSync position change (%) |
| `SYNC_DELTA_BETWEEN_CLIENTS_PERCENT` | `0.5` | Min cross-client position change (%) |
| `SYNC_DELTA_KOSYNC_WORDS` | `400` | Min KoSync word count change |
| `FUZZY_MATCH_THRESHOLD` | `80` | Fuzzy match score threshold for suggestions |
| `SUGGESTIONS_ENABLED` | `false` | Enable automatic pairing suggestions |
| `EBOOK_CACHE_SIZE` | `3` | Number of ebooks to cache locally |
| `ABS_SOCKET_DEBOUNCE_SECONDS` | `30` | Debounce for Socket.IO events |

### Advanced

| Variable | Default | Description |
|---|---|---|
| `JOB_MAX_RETRIES` | `5` | Max retries for failed background jobs |
| `JOB_RETRY_DELAY_MINS` | `15` | Minutes between retries |
| `MONITOR_INTERVAL` | `3600` | Health monitor interval (seconds) |
| `REPROCESS_ON_CLEAR_IF_NO_ALIGNMENT` | `true` | Re-process alignment when progress is cleared |

---

### Securing API secrets at rest

PageKeeper encrypts API keys, tokens, and passwords (e.g. `HARDCOVER_TOKEN`,
`BOOKFUSION_API_KEY`, `KOSYNC_KEY`) before storing them in the SQLite database.
Encryption uses Fernet with a key derived from a master secret that is **never
written to the database**.

The master secret is discovered in this order:

1. `PAGEKEEPER_SETTINGS_ENCRYPTION_KEY` — the recommended, dedicated secret.
2. The persistent Flask secret (`FLASK_SECRET_KEY`, or the auto-generated
   `/data/.flask_secret_key` file) as a fallback.

To set a dedicated key, generate a strong value and pass it as an environment
variable:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

```yaml
environment:
  - PAGEKEEPER_SETTINGS_ENCRYPTION_KEY=your-generated-secret
```

Existing plaintext secrets are migrated to encrypted form automatically on the
next startup — no manual steps are needed, and the migration is idempotent.
Before that one-way migration encrypts the first secret, PageKeeper writes a
timestamped backup of the database next to it
(`database.db.pre-settings-encryption-YYYYMMDD-HHMMSS-*`). Backups are created
with owner-only (`0600`) permissions, and older matching backups are tightened
to `0600` on the next settings migration check. If the backup cannot be
written the migration is skipped and your plaintext secrets are left untouched,
so an upgrade never encrypts without leaving a recovery point. The backup is
only created when there is at least one plaintext secret to migrate.

Setting a dedicated `PAGEKEEPER_SETTINGS_ENCRYPTION_KEY` is **strongly
recommended**: it keeps your encryption key independent of the Flask session
secret, so rotating or regenerating the session secret never strands your stored
secrets. The active key source is logged at startup (the source class only,
never the key value) to help diagnose wrong-key errors.

**Key loss still means re-entering secrets.** If you lose the master secret,
encrypted secret *values* cannot be decrypted and must be re-entered in
**Settings**. The pre-encryption backup gives you an upgrade recovery path (the
pre-migration plaintext), but it is not a substitute for backing the key up
alongside your `data/` directory. PageKeeper preserves undecryptable secret rows
rather than overwriting them, and logs which secrets could not be decrypted (by
name only) so the condition is visible.

**Key rotation:** to rotate the master secret, move the old value to
`PAGEKEEPER_SETTINGS_ENCRYPTION_KEY_PREVIOUS` and set the new value in
`PAGEKEEPER_SETTINGS_ENCRYPTION_KEY`. PageKeeper keeps decrypting with the
previous key while re-encrypting writes under the new key. Remove the previous
key once all secrets have been re-saved.

## 8. Volume Reference

| Container Path | Purpose | Required | Mode |
|---|---|---|---|
| `/data` | Database, cache, logs, transcripts | Yes | `rw` |
| `/books` | EPUB ebook files (for alignment) | No* | `ro` |
| `/storyteller-import` | Optional Storyteller watched folder | No | `rw` |
| `/storyteller-data` | Storyteller v2 processing directory for word timing | No | `ro` |

\* Calibre Desktop and Grimmory can supply EPUBs without a `/books` mount.

### What lives in `/data`

```
/data/
  database.db          # SQLite database (settings, books, alignment maps)
  audio_cache/         # Cached audio segments for transcription
  epub_cache/          # Includes the exact Calibre editions saved for tracking and alignment
  logs/                # Application logs
  transcripts/         # Whisper transcription output
  covers/              # Cached book covers
```

---

## 9. Updating

```bash
cd pagekeeper
docker compose pull
docker compose up -d
```

Database migrations run automatically on startup. Your data in `./data` is preserved across updates.

---

## 10. Troubleshooting

### Container won't start

```bash
docker compose logs --tail=50    # Check for error messages
```

Common issues:
- **Port conflict**: Another service is using port 4477. Change the host port in your compose file (e.g. `8080:4477`).
- **Permission error on `/data`**: PageKeeper runs as UID 1000. For a newly created, empty data directory on Linux, run `sudo chown 1000 ./data` from the Compose directory.

### Internal server error on dashboard

Check the logs for the specific Python traceback:
```bash
docker compose logs --tail=100 | grep -A 10 "ERROR"
```

### Integration won't connect

1. Go to Settings and click the **Test** button next to the service
2. Ensure the service URL is reachable from inside the Docker container (use Docker network names, not `localhost`)
3. Check that API keys and credentials are correct

### Alignment fails

- Check access to the EPUB in `/books`, Grimmory or the saved Calibre copy in `/data/epub_cache`
- Check that `ffmpeg` is working: `docker exec pagekeeper ffmpeg -version`
- Try a larger Whisper model if transcription quality is poor
- Check `/data/logs/` for detailed error output

### Database issues

Database upgrades fail closed when migration history or required schema is
missing. Pre-Alembic databases are upgraded automatically only when all four
original baseline tables (`books`, `hardcover_details`, `states`, and `jobs`)
and their baseline columns are present. Partial or manually altered legacy
schemas must be restored from backup or repaired before PageKeeper will start;
they are never stamped as current automatically.

The database is a SQLite file at `/data/database.db`. To reset:
```bash
docker compose down
rm ./data/database.db
docker compose up -d
```
This will lose all settings and data. Migrations will recreate the schema on next startup.

### KoSync not syncing

1. Verify KoSync is enabled in Settings
2. Check that the username and password match between PageKeeper and KOReader
3. If using split-port mode, ensure the correct port is exposed and your KOReader points to the right URL
4. Test connectivity: `curl http://localhost:4477/healthcheck`

---

## 11. Local Development (Non-Docker)

For development without Docker:

### Prerequisites

- Python 3.11.5+
- `ffmpeg` installed and on PATH

### Setup

```bash
git clone https://github.com/serabi/pagekeeper.git
cd pagekeeper
pip install -r requirements.txt
mkdir -p data
alembic upgrade head
python -m src.web_server
```

The server starts at `http://localhost:4477` with the database at `data/database.db`.

### Running Tests

Tests require Docker (for the `ffmpeg` dependency):

```bash
./run-tests.sh                              # Full suite
./run-tests.sh tests/test_sync_manager.py   # Single file
./run-tests.sh -k "test_name" -v            # Filtered + verbose
```
