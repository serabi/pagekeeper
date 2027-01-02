# PageKeeper

<div align="center">

<img src="static/icon-180.png" alt="PageKeeper" width="128">

[![License](https://img.shields.io/github/license/serabi/pagekeeper?cacheSeconds=3600)](LICENSE)
[![Release](https://img.shields.io/github/v/release/serabi/pagekeeper)](https://github.com/serabi/pagekeeper/releases)
[![Snyk Security](https://snyk.io/test/github/serabi/pagekeeper/badge.svg)](https://snyk.io/test/github/serabi/pagekeeper)
[![CodeRabbit Reviews](https://img.shields.io/coderabbit/prs/github/serabi/pagekeeper?labelColor=171717&color=FF570A&label=CodeRabbit+Reviews)](https://coderabbit.ai)

</div>

---

PageKeeper is a self-hosted reading journal for ebooks and audiobooks. Keep track of what you're reading, when you finished it and the notes you made along the way.

If you listen on your commute and read at home, pair your audiobook with its EPUB. PageKeeper matches the narration to the text so you can pick up at the same passage on your e-reader.

The Dashboard shows your five most recent books in progress above the library. **Reading Activity** shows books in progress from your connected apps. Review a suggested match, find the other format yourself or track just the one you have.

## Getting started

You'll need Docker with Compose v2 or newer. You can [try PageKeeper with a single EPUB](QUICKSTART.md) before connecting any services.

**Keep port 4477 on a trusted network.** The dashboard has no sign-in. Anyone with direct access on your LAN can change settings.

Create a folder called `pagekeeper` on the computer that will host it. Inside that folder, create an empty `data` directory and save the following as `docker-compose.yml`. Change the timezone to yours.

```yaml
services:
  pagekeeper:
    image: ghcr.io/serabi/pagekeeper:latest
    restart: unless-stopped
    environment:
      - TZ=America/New_York
    volumes:
      - ./data:/data
    ports:
      - "4477:4477"
```

On Linux, if the new empty folder belongs to a user other than UID 1000, run `sudo chown 1000 ./data` so PageKeeper can write to it.

Run these commands from the `pagekeeper` directory.

```bash
docker compose up -d
docker compose ps
curl -fsS http://localhost:4477/readyz
```

The first start can take a minute. Once the container is healthy, the last command should return `{"ready":true,"reason":"ok"}`. Open [the dashboard](http://localhost:4477) on the host. From another device on the same LAN, use the host's address instead, for example `http://192.168.1.20:4477`.

An empty library is normal. Open **Settings** to connect a service, or [mount a folder of EPUBs](QUICKSTART.md#add-a-local-epub). Then choose **Add Book**. The [example Compose file](docker-compose.example.yml) includes optional settings. The [installation guide](FULL-INSTALLATION-GUIDE.md) covers each integration and troubleshooting.

## Supported platforms

| Platform | What it does |
|---|---|
| [Audiobookshelf](https://www.audiobookshelf.org/) | Main audiobook server |
| [KOReader](https://koreader.rocks/) (via KoSync) | E-ink reader progress (Boox, Kobo, jailbroken Kindle, etc.) |
| [Storyteller](https://storyteller-platform.gitlab.io/storyteller/) | Two-way progress sync, book uploads and read-aloud alignment on v3, with v2 compatibility |
| [Calibre Desktop](BOOKFUSION.md#send-an-epub-from-calibre-desktop) | Browse EPUBs, track a book, pair it with an audiobook or send it to BookFusion |
| [Grimmory](https://github.com/grimmory-tools/grimmory) | Ebook library and shelf manager, with [Kobo sync](KOBO.md) |
| [Hardcover](https://hardcover.app/) | Reading progress, status, ratings and dates |
| [BookFusion](https://bookfusion.com/) | [Send EPUBs, import highlights and track progress](BOOKFUSION.md), including experimental two-way Audiobookshelf sync |

Use the services you already have. If you'd like to see another one supported, please open an issue or a pull request.

### Tracking with Hardcover

Add your token in Settings and use Test Connection. On a book, choose Hardcover to
link it by title, URL or ID. Pick an edition with pages or an audio duration, or
choose no specific edition for status tracking without progress. You can enter a
percentage on the book page even without a connected reader. New positions from
a paired BookFusion ebook also update Hardcover without an audiobook.

PageKeeper retries pending progress and status changes when sync runs. Edit dates
locally in the journal, then use the date controls to send or import corrections.
If you see **Check read**, review the latest session on Hardcover. If its start
falls after your local finish, check both dates in PageKeeper and sync the dates
to confirm the correction. A different or finished read stays protected.

Use **Read Again** on a completed book to start at zero and keep previous reads.
If BookFusion progress is linked, confirm unlinking it first. Your place in
BookFusion stays unchanged. **Unlink** in the Hardcover menu cancels pending
changes for that book and leaves your Hardcover history and PageKeeper journal
intact.

---

## How it works

PageKeeper runs three sync layers simultaneously, from fastest to slowest:

1. **Instant sync** — Listens to Audiobookshelf's Socket.IO stream and KOReader's KoSync updates in real time. When you pause an audiobook or push an update from KoReader via KoSync, PageKeeper picks up the change within seconds.

2. **Per-client polling** — Lightweight checks against individual services (Storyteller, Grimmory) at their own intervals. Only triggers a sync when the position has actually changed.

3. **Scheduled full sync** — A background sweep every few minutes that catches anything the other layers missed.

When a position change is detected, PageKeeper converts it to every other format (timestamp to percentage, percentage to EPUB position, etc.) and pushes updates to all connected clients. A write-tracker prevents feedback loops — if PageKeeper just pushed a position to a client, it ignores the echo that comes back.

---

## Choose a theme and font

Open **Settings → General → Theme** to switch between nine themes. PageKeeper starts with Catppuccin Macchiato. You can also choose Mocha, Frappé, Latte, VICI Retro, or the light and dark versions of Lilac Dusk and Raspberry Sunrise.

Under **Body font**, choose **OpenMono Kinky** for monospaced text or **Theme default** to restore the original font. Headings keep their theme’s typeface.

Both choices apply immediately and stay in this browser.

![General settings with Macchiato selected in the Theme menu](static/settings-macchiato.png)

## Local Whisper on CPU

On Linux with cgroup v2, the `tiny` model with CPU int8 can transcribe up to four five-minute chunks at once. PageKeeper shares four decoder threads across the workers and saves each finished chunk separately. It uses fewer workers for short audio parts and when CPU or memory is limited.

Set `WHISPER_CPU_WORKERS=2` in the container environment to cap parallel work or `WHISPER_CPU_WORKERS=1` to process one chunk at a time. The default is `auto`. If PageKeeper cannot read Linux resource limits, it uses one worker unless you explicitly select `2` or `4`. Other models and GPU transcription stay on one worker.

### Re-aligning a book

After a successful local Whisper alignment, PageKeeper keeps a compressed transcript in `/data/audio_cache`. The newest transcripts share a 256 MiB limit. These files contain text from your audiobooks, so keep the data directory and backups private.

**Re-align Book** downloads the audio again to check its contents. Unchanged parts can skip transcription when the Whisper model and timing settings still match. Select **Delete the saved transcript** to remove that copy. PageKeeper checks for Storyteller or embedded timing data before transcribing again. Deleting a book mapping also removes its saved transcript.

## Dashboard access through a reverse proxy

Dashboard administrator access covers settings changes, connection tests, logs, Library Browser, Calibre pairing and BookFusion actions such as uploads, highlight sync and progress linking. A direct local or private network connection has this access.

If your reverse proxy authenticates dashboard administrators, set `PAGEKEEPER_TRUST_DASHBOARD_PROXY=true` in the PageKeeper environment to enable these controls through it. Keep the PageKeeper listener private, preserve the dashboard host, and have the proxy set `X-Forwarded-Proto` for HTTPS requests.

### Securing API secrets at rest

PageKeeper automatically encrypts saved API keys, tokens and passwords. By default, the encryption key comes from your Flask secret. We recommend [setting a separate encryption key](FULL-INSTALLATION-GUIDE.md#securing-api-secrets-at-rest) and backing it up securely. If you lose the key, you'll need to re-enter your credentials in **Settings**.

## Updating

Run these commands from your existing PageKeeper directory. Keep your Compose file and back up the entire `data` directory and any separate encryption key before upgrading.

```bash
docker compose pull
docker compose up -d
```

### Pinning a Version

By default, `docker-compose.example.yml` uses the `latest` tag. To pin to a specific release:

```yaml
image: ghcr.io/serabi/pagekeeper:0.1.21
```

Available tags are listed on the [packages page](https://github.com/serabi/pagekeeper/pkgs/container/pagekeeper).

---

## Raspberry Pi / ARM64

The core app — sync, dashboard, reading tracker, database — runs on ARM64 (including Raspberry Pi 4/5) with no changes. Expect **~80–150 MB RAM** for normal use.

The published Docker image includes an ARM64 build with `faster-whisper`. If [Storyteller](https://storyteller-platform.gitlab.io/storyteller/) has already aligned your book, PageKeeper can reuse those timings. [Storyteller v3 setup](FULL-INSTALLATION-GUIDE.md#storyteller) requires only a server URL and account for direct uploads and alignment.

Local Whisper transcription uses more memory than tracking alone. The `base` model needs **~1 GB RAM**, while `large-v3` can require **4–8 GB**.

---

## App Infrastructure

This app is built with Python 3.13 and Flask, using SQLAlchemy with SQLite for persistence and Alembic for database migrations. It runs in a Docker container based on `python:3.13-slim`, with ffmpeg for audio processing and faster-whisper installed in-container for speech-to-text transcription. The frontend uses vanilla JavaScript, HTML, and CSS. Dependency injection is handled by dependency-injector, and real-time communication with Audiobookshelf uses python-socketio.

This app does rely heavily on AI coding tools. The tools are directed by a human and I do read the code generated, but I do want to be up front that I am not writing most of the code directly. I run Snyk security to help catch security issues, and CodeRabbit.io's free plan on every PR to help catch bugs in the code. I have made every effort to make this app secure and stable, but there may be issues. Please report any issues that you find! 


## Origin story

This project started as a fork of [abs-kosync-bridge](https://github.com/cporcellijr/abs-kosync-bridge), a neat project that syncs Audiobookshelf positions across ebooks. Major kudos to [cporcellijr](https://github.com/cporcellijr) for the original idea and implementation.

I wanted a reading journal that could follow me between formats and bring in my BookFusion highlights. If you only need to sync audiobook and ebook positions, the original project may be a better fit.

I maintain PageKeeper on my own. [Contributions are welcome](CONTRIBUTING.md).

## License

[MIT](LICENSE)
