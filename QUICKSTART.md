# Try PageKeeper with one EPUB

You need Docker with Compose v2 or newer and a DRM-free EPUB. You can try this without an audiobook server, API keys or an account. Keep the dashboard on a trusted LAN because it has no sign-in.

## Start PageKeeper

For a fresh install, create a folder on the computer that runs Docker. If you already have PageKeeper, keep your existing Compose file and skip to [Add a local EPUB](#add-a-local-epub).

```bash
mkdir pagekeeper && cd pagekeeper
mkdir data
```

Save this as `docker-compose.yml` in that folder. Change the timezone to yours.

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

```bash
docker compose up -d
docker compose ps
```

Once the container is healthy, open [PageKeeper](http://localhost:4477) on the same computer. From another device on the LAN, replace `localhost` with the Docker host's LAN address. You should see an empty library.

## Add a local EPUB

1. Create a folder called `books` beside `docker-compose.yml` and copy your EPUB into it.
2. Under `volumes`, keep the data mount and add the books folder. The `:ro` lets PageKeeper read the files without modifying them.

   ```yaml
   volumes:
     - ./data:/data
     - ./books:/books:ro
   ```

3. Run `docker compose up -d` again from the same folder.
4. Open **Add Book**, choose **Ebook Only**, and search for part of the filename. Select your book and click **Add eBook**.
5. Look for the book on the Dashboard. To check that your data persists, run `docker compose restart` and refresh the page once the container is healthy.

## If something goes wrong

- **Dashboard won't open**. Run `docker compose ps` and `docker compose logs --tail=50`. Check that port 4477 is available and that PageKeeper can write to `./data`.
- **Ebook Only is disabled**. Check that the books mount is under the PageKeeper service and run `docker compose up -d` after editing the file.
- **Search finds nothing**. Run `docker compose exec pagekeeper ls /books`. If the EPUB isn't listed, check the folder on the Docker host.

When you're ready, [connect your reading apps](FULL-INSTALLATION-GUIDE.md#4-integration-setup) in **Settings**. For an audiobook, choose **Audio Only** in **Add Book**. To pair both formats, choose **Match**.
