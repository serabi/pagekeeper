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
  - [Grimmory](#grimmory)
  - [Calibre-Web Automated (CWA)](#calibre-web-automated-cwa)
  - [Hardcover](#hardcover)
  - [BookFusion](#bookfusion)
  - [Libby](#libby)
- [5. Cross-Format Sync (Alignment)](#5-cross-format-sync-alignment)
  - [Ebook Sources](#ebook-sources)
  - [Whisper Transcription](#whisper-transcription)
  - [GPU Acceleration](#gpu-acceleration)
  - [Deepgram (Cloud Transcription)](#deepgram-cloud-transcription)
  - [Whisper.cpp (External Server)](#whispercpp-external-server)
  - [Storyteller Native Alignment](#storyteller-native-alignment)
- [6. Split-Port Mode (Exposing KoSync)](#6-split-port-mode-exposing-kosync)
- [7. Telegram Notifications](#7-telegram-notifications)
- [8. Environment Variable Reference](#8-environment-variable-reference)
- [9. Volume Reference](#9-volume-reference)
- [10. Updating](#10-updating)
- [11. Troubleshooting](#11-troubleshooting)
- [12. Local Development (Non-Docker)](#12-local-development-non-docker)

---

## Prerequisites

- **Docker** and **Docker Compose** (v2+) (or similar - I personally use OrbStack on a Mac Mini as my main Docker setup)
- A machine on your local network (Linux, macOS, or Windows with WSL2)
- (Optional) An NVIDIA GPU with [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) for Whisper acceleration (**note:** I do not currently have access to an NVIDIA GPU, so I cannot test this feature thoroughly. If you test it and run into bugs, please let me know!)

> **Security note:** PageKeeper's dashboard currently has no built-in authentication. Do not expose port 4477 to the internet. See [Split-Port Mode](#6-split-port-mode-exposing-kosync) if you need to expose the KoSync API. Settings writes, connection tests, and logs are available on a direct private-network dashboard. If you put that dashboard behind a reverse proxy, restrict access at the proxy and set `PAGEKEEPER_TRUST_DASHBOARD_PROXY=true` to enable those routes for proxied dashboard users.

---

## 1. Download and Configure

Create a directory for PageKeeper and download the example compose file:

```bash
mkdir pagekeeper && cd pagekeeper
mkdir data
curl -O https://raw.githubusercontent.com/serabi/pagekeeper/main/docker-compose.example.yml
cp docker-compose.example.yml docker-compose.yml
```

Here is the minimal configuration (what the example file provides):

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
    # image: ghcr.io/serabi/pagekeeper:0.1.3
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
      # Only needed for cross-format sync if you're NOT using Grimmory or CWA
      # - /path/to/ebooks:/books:ro

      # === OPTIONAL — Storyteller ===
      # For submitting books to Storyteller (PageKeeper copies ebook + audio here)
      # - /path/to/storyteller/import:/storyteller-import
      # For detecting when Storyteller finishes processing (native alignment)
      # - /path/to/storyteller/data:/storyteller-data:ro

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
curl http://localhost:4477/healthcheck   # Quick health check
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
3. Enter `http://<pagekeeper-ip>:4477` (or the split-port URL — see [Section 7](#7-split-port-mode-exposing-kosync))
4. Enter the same username and password

### Storyteller

A narrated ebook platform that creates aligned EPUB3s with read-along audio. PageKeeper can submit books to Storyteller for processing and use its word-level timing data for alignment (instead of running Whisper locally).

Configure in **Settings > Storyteller**:

| Field | Description |
|---|---|
| **Server URL** | e.g. `http://storyteller:8001` |
| **Username** | Storyteller login username |
| **Password** | Storyteller login password |
| **Import Directory** | Path inside the container to Storyteller's import folder (for submitting books) |
| **Assets Directory** | Path inside the container to Storyteller's data folder (for detecting completion) |
| **Force Storyteller** | When enabled, all books are automatically submitted to Storyteller instead of using Whisper |

Add the volume mounts to your `docker-compose.yml`:

```yaml
volumes:
  # For submitting books — PageKeeper copies ebook + audio here
  - /path/to/storyteller/import:/storyteller-import
  # For detecting completion and native alignment
  - /path/to/storyteller/data:/storyteller-data:ro
```

Then set **Import Directory** to `/storyteller-import` and **Assets Directory** to `/storyteller-data` in Settings.

**How submission works:** When matching a book, check "Submit to Storyteller" (or enable Force Storyteller mode). PageKeeper copies the EPUB and audio files to Storyteller's import directory, waits for Storyteller to detect them, then triggers processing via the API. Once Storyteller finishes, PageKeeper uses its word-level timeline for alignment — Whisper does not run locally.

### Grimmory

An ebook library manager. PageKeeper can fetch ebook metadata and files through Grimmory's API, removing the need for a direct volume mount.

Configure in **Settings > Grimmory**:

| Field | Description |
|---|---|
| **Server URL** | e.g. `http://grimmory:5000` |
| **Username** | Grimmory login |
| **Password** | Grimmory password |
| **Library ID** | Target library ID in Grimmory |
| **Shelf Name** | Shelf to use for tracking (default: `Kobo`) |
| **Label** | Display name in PageKeeper UI (default: `Grimmory`) |

### Calibre-Web Automated (CWA)

An alternative ebook source. PageKeeper searches CWA via its OPDS feed.

Configure in **Settings > CWA**:

| Field | Description |
|---|---|
| **Server URL** | e.g. `http://calibre-web:8083` |
| **Username** | CWA login |
| **Password** | CWA password |

### Hardcover

A social book tracking service. PageKeeper syncs reading status and progress bidirectionally with Hardcover, and can push journal notes.

Configure in **Settings > Hardcover**:

| Field | Description |
|---|---|
| **API Token** | Your Hardcover API bearer token |

### Libby

1. In Libby, open **Copy To Another Device** and get the eight-digit Sonos setup code.
2. In PageKeeper, open **Settings > Libby**, enter the code and choose **Connect shelf**. Use **Refresh shelf** to check the connection again.
3. Open **Review loans and holds** to match a loan to the edition in your library or add a hold to Want to Read.

To import reading percentages as well, expand **Optional reading progress access** and follow the browser token instructions. You can remove this access separately and keep your shelf connected. PageKeeper can share percentages with compatible configured services. Your reading position in Libby stays under your control.

### BookFusion

An eBook reader with EPUB3 support. Limited integration — PageKeeper can import highlights and reading data. BookFusion does not support bidirectional sync. They are working to bring KoSync to BookFusion so hopefully this will change in the future. 

Configure in **Settings > BookFusion**:

| Field | Description |
|---|---|
| **Highlights API Key** | From BookFusion's [Obsidian plugin page](https://www.bookfusion.com/obsidian) — used to sync highlights |
| **Upload API Key** | From BookFusion's [Calibre plugin page](https://www.bookfusion.com/calibre) — used to upload books |

---

## 5. Cross-Format Sync (Alignment)

The cross-format sync aligns your position between audiobooks and ebooks. This process requires an **alignment map** — a lookup table that converts between audio timestamps and ebook character positions.

### Ebook Sources

PageKeeper needs access to your EPUB files to build alignment maps. Three options, in order of simplicity:

1. **Grimmory** — PageKeeper fetches EPUBs through the Grimmory API. No volume mount needed. Just configure the Grimmory integration.

2. **CWA** — Same idea as Grimmory - PageKeeper fetches EPUBs through CWA's OPDS API.

3. **Mount a volume** — If you don't want to run a book server, you can point `/books` at your EPUB directory:
   ```yaml
   volumes:
     - /path/to/your/ebooks:/books:ro
   ```

### Whisper Transcription

When Storyteller native alignment and SMIL data aren't available, PageKeeper falls back to transcribing a segment of the audiobook using Whisper, then fuzzy-matching it against the EPUB text.

Choose where to process audio in the **Transcription Engine** settings. Select **On this server** for local processing, **Use a Whisper server** for your own endpoint, or **Deepgram (Cloud)**. Choose **Test with audio sample** to try the selected backend with one second of silence. The local model may download on first use.

The dashboard book card shows which phase is running. If processing stops, open the card menu and choose **Retry Transcription**. PageKeeper reuses verified completed parts. Older jobs without a usable checkpoint start from the beginning. To stop a running job and keep the book, choose **Cancel transcription**.

Local model settings:

| Setting | Env Var | Default | Description |
|---|---|---|---|
| **Model** | `WHISPER_MODEL` | `tiny` | Whisper model size: `tiny`, `base`, `small`, `medium`, `large` |
| **Device** | `WHISPER_DEVICE` | `auto` | `auto`, `cpu`, or `cuda` |
| **Compute Type** | `WHISPER_COMPUTE_TYPE` | `auto` | `auto`, `int8`, `float16`, `float32` |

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

### Deepgram (Cloud Transcription)

As an alternative to local Whisper, you can use Deepgram's cloud transcription API:

| Setting | Env Var | Default |
|---|---|---|
| **API Key** | `DEEPGRAM_API_KEY` | (none) |
| **Model** | `DEEPGRAM_MODEL` | `nova-2` |

### Whisper.cpp (External Server)

You can also offload transcription to an external [Whisper.cpp](https://github.com/ggerganov/whisper.cpp) server:

| Setting | Env Var | Description |
|---|---|---|
| **Server URL** | `WHISPER_CPP_URL` | URL of your Whisper.cpp server |

### Storyteller Alignment

If you already use Storyteller for narrated EPUB3s, PageKeeper can reuse its word-level timing data for alignment instead of running Whisper separately. This avoids duplicating transcription work — Storyteller already did it.

Two ways to use it:

1. **Submit via PageKeeper** — When matching a book, check "Submit to Storyteller" or enable Force Storyteller mode. PageKeeper copies the EPUB and audio to Storyteller's import directory, triggers processing, and waits for completion. The book skips Whisper entirely.

2. **Use existing Storyteller books** — If a book already exists in Storyteller and has been processed, PageKeeper reads its timing data directly.

Requirements:
- Mount Storyteller's import and data directories (see [Storyteller integration](#storyteller))
- Configure the Server URL, credentials, Import Directory, and Assets Directory in Settings

PageKeeper checks for Storyteller data first, then SMIL data in the EPUB, and only falls back to Whisper if neither is available.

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

## 7. Telegram Notifications

PageKeeper can send log notifications to a Telegram chat.

Configure in **Settings > Telegram**:

| Setting | Env Var | Description |
|---|---|---|
| **Bot Token** | `TELEGRAM_BOT_TOKEN` | Token from [@BotFather](https://t.me/botfather) |
| **Chat ID** | `TELEGRAM_CHAT_ID` | Your Telegram chat or group ID |
| **Log Level** | `TELEGRAM_LOG_LEVEL` | Minimum level to send: `ERROR` (default), `WARNING`, `INFO` |

---

## 8. Environment Variable Reference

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
| `STORYTELLER_USER` | (none) | Storyteller username |
| `STORYTELLER_PASSWORD` | (none) | Storyteller password |
| `STORYTELLER_IMPORT_DIR` | (none) | Path to Storyteller's import directory (for submissions) |
| `STORYTELLER_ASSETS_DIR` | (none) | Path to Storyteller's data directory (for completion detection) |
| `STORYTELLER_FORCE_MODE` | `false` | Auto-submit all books to Storyteller, skip Whisper |
| `STORYTELLER_IMPORT_DETECT_TIMEOUT` | `120` | Seconds to wait for Storyteller to detect imported files |

### Grimmory

| Variable | Default | Description |
|---|---|---|
| `GRIMMORY_ENABLED` | `false` | Enable Grimmory integration |
| `GRIMMORY_SERVER` | (none) | Grimmory server URL |
| `GRIMMORY_USER` | (none) | Grimmory username |
| `GRIMMORY_PASSWORD` | (none) | Grimmory password |
| `GRIMMORY_LIBRARY_ID` | (none) | Target library ID |
| `GRIMMORY_SHELF_NAME` | `Kobo` | Shelf name for tracking |
| `GRIMMORY_LABEL` | `Grimmory` | Display label in UI |

### Calibre-Web Automated (CWA)

| Variable | Default | Description |
|---|---|---|
| `CWA_ENABLED` | `false` | Enable CWA integration |
| `CWA_SERVER` | (none) | CWA server URL |
| `CWA_USERNAME` | (none) | CWA username |
| `CWA_PASSWORD` | (none) | CWA password |

### Hardcover

| Variable | Default | Description |
|---|---|---|
| `HARDCOVER_ENABLED` | `false` | Enable Hardcover sync |
| `HARDCOVER_TOKEN` | (none) | Hardcover API token |

### Libby

1. In Libby, open **Copy To Another Device** and get the eight-digit Sonos setup code.
2. In PageKeeper, open **Settings > Libby**, enter the code and choose **Connect shelf**. Use **Refresh shelf** to check the connection again.
3. Open **Review loans and holds** to match a loan to the edition in your library or add a hold to Want to Read.

To import reading percentages as well, expand **Optional reading progress access** and follow the browser token instructions. You can remove this access separately and keep your shelf connected. PageKeeper can share percentages with compatible configured services. Your reading position in Libby stays under your control.

### BookFusion

| Variable | Default | Description |
|---|---|---|
| `BOOKFUSION_ENABLED` | `false` | Enable BookFusion integration |
| `BOOKFUSION_API_KEY` | (none) | BookFusion API key |
| `BOOKFUSION_UPLOAD_API_KEY` | (none) | BookFusion upload API key |

### Whisper / Transcription

| Variable | Default | Description |
|---|---|---|
| `WHISPER_MODEL` | `tiny` | Whisper model size |
| `WHISPER_DEVICE` | `auto` | `auto`, `cpu`, or `cuda` |
| `WHISPER_COMPUTE_TYPE` | `auto` | Compute precision |
| `DEEPGRAM_API_KEY` | (none) | Deepgram cloud API key |
| `DEEPGRAM_MODEL` | `nova-2` | Deepgram model |
| `WHISPER_CPP_URL` | (none) | External Whisper.cpp server URL |

### Telegram

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_ENABLED` | `false` | Enable Telegram notifications |
| `TELEGRAM_BOT_TOKEN` | (none) | Telegram bot token |
| `TELEGRAM_CHAT_ID` | (none) | Telegram chat ID |
| `TELEGRAM_LOG_LEVEL` | `ERROR` | Minimum log level to send |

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

## 9. Volume Reference

| Container Path | Purpose | Required | Mode |
|---|---|---|---|
| `/data` | Database, cache, logs, transcripts | Yes | `rw` |
| `/books` | EPUB ebook files (for alignment) | No* | `ro` |
| `/storyteller-import` | Storyteller import directory (for book submissions) | No | `rw` |
| `/storyteller-data` | Storyteller data directory (for completion detection and native alignment) | No | `ro` |

\* Not needed if you use Grimmory or CWA to fetch ebooks via API.

### What lives in `/data`

```
/data/
  database.db          # SQLite database (settings, books, alignment maps)
  audio_cache/         # Cached audio segments for transcription
  logs/                # Application logs
  transcripts/         # Whisper transcription output
  covers/              # Cached book covers
```

---

## 10. Updating

```bash
cd pagekeeper
docker compose pull
docker compose up -d
```

Database migrations run automatically on startup. Your data in `./data` is preserved across updates.

---

## 11. Troubleshooting

### Container won't start

```bash
docker compose logs --tail=50    # Check for error messages
```

Common issues:
- **Port conflict**: Another service is using port 4477. Change the host port in your compose file (e.g. `8080:4477`).
- **Permission error on `/data`**: Ensure the directory exists and is writable: `mkdir -p ./data && chmod 777 ./data`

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

- Ensure PageKeeper can access the EPUB file (via `/books` mount, Grimmory, or CWA)
- Check that `ffmpeg` is working: `docker exec pagekeeper ffmpeg -version`
- Try a larger Whisper model if transcription quality is poor
- Check `/data/logs/` for detailed error output

### Database issues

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

## 12. Local Development (Non-Docker)

For development without Docker:

### Prerequisites

- Python 3.11+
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

Tests require Docker (for `epubcfi` and `ffmpeg` dependencies):

```bash
./run-tests.sh                              # Full suite
./run-tests.sh tests/test_sync_manager.py   # Single file
./run-tests.sh -k "test_name" -v            # Filtered + verbose
```
