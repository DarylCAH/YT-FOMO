# YT-FOMO: Never Miss a Live Stream Again

Have you ever gone back to watch a live broadcast only to find it’s gone private? That “uh oh” feeling has a name:
YT FOMO - the fear of missing out on a live stream.

YT‑FOMO solves it. The moment a channel goes live, YT‑FOMO records the broadcast for you and saves it to your own storage. No more “video unavailable” surprises after the stream ends.

Dark‑mode web UI (only, not an option) · Multi‑channel ready · Per‑channel folders · Real‑time progress · One‑click downloads · Lightweight API · Runs great in Docker

---

## Why you’ll love it

- **Catch every live, automatically** — YT‑FOMO polls each channel’s “live” endpoint and only records when a broadcast is actually live. No wasted disk on replays.
- **Your archive, your rules** — Recordings are written straight to your disk as `.mkv` files under `./downloads/<channel_name>/…`, so you can watch on your terms.
- **Stay in the loop** — Optional Gotify notifications when a stream starts and when it ends (with duration and size). No more babysitting tabs.
- **See progress at a glance** — Clear “Live” / “Not recording” badges, percent complete, ETA, and current filename in a clean, dark UI.
- **Handles hiccups** — If a stream drops and restarts, YT‑FOMO quickly re‑checks and starts a new recording so you don’t miss the rest.
- **Self‑updating recorder** — The capture backend is updated after every successful recording and once per day to keep up with platform changes.
- **Ops‑friendly** — Per‑channel logs, a simple `/api/status`, `/metrics` for Prometheus, and `/healthz` for uptime checks.

What it looks like:

![Screenshot](./screenshot/Screenshot.png)

---

## Quickstart (Docker Compose)

You can run this on your own machine and visit `http://localhost:8090`, or deploy it on a home server/VPS and access it via `http://<your-server-ip>:8090`. There’s no built‑in login; if you expose it to the internet, put it behind a reverse proxy with auth.

Prerequisites: `git` and `docker` (or Docker Desktop).

```bash
# 1) Clone the repo (or your fork)
git clone https://github.com/DarylCAH/YT-FOMO.git
cd YT-FOMO

# 2) Configure and create local folders
cp .env.example .env     # edit .env (HOST_PORT, GOTIFY_URL/GOTIFY_TOKEN, retention, etc.)
mkdir -p downloads data  # local storage mounts for recordings and app state

# 3) Build & run
docker compose up -d --build

# 4) Open the UI
# On this machine:   http://localhost:8090
# On your LAN/Server: http://<your-server-ip>:8090
```

Add a channel URL (or its `/live` link), click **Find channel**, then **Add**. When the channel goes live, recording starts automatically; switch **Record every stream** off for a channel to be asked per stream instead. Finished files appear under `./downloads/<channel_name>/…`. Use **Download** / **Delete** from the UI.

---

## Configuration (via `.env`)

These map directly to the `environment:` section in `docker-compose.yml`:

- `HOST_PORT` (default `8090`) — host port for the web UI and API
- `INTERVAL_SECONDS` (default `60`) — how often to probe each channel when idle
- `GOTIFY_URL`, `GOTIFY_TOKEN` — optional push notifications on start/end
- `CLEANUP_MIN_AGE_HOURS` (default `24`) — recordings newer than this are never suggested for deletion
- `CHECK_ON_OPEN_HOURS` (default `3`) — opening the page asks YouTube again about recordings last checked longer ago than this; otherwise once a day
- `TZ` — container timezone (affects timestamps)
- Retention (optional):
  - `RETAIN_MAX_DAYS` (default `0`) — delete recordings older than N days
  - `RETAIN_MAX_SIZE_GB` (default `0`) — per‑channel size cap in GB; prunes oldest files when exceeded
  - `CLEAN_PART_AGE_HOURS` (default `0`) — remove stale partial segments older than N hours

### Volumes

- `./downloads:/downloads` — where recordings are stored
- `./data:/data` — channel list, pictures and app state

Each recording also gets a picture (`.jpg`) and a title file (`.nfo`) beside it, which media servers such as Jellyfin read.

---

## Endpoints (for power users)

- `GET /` — Web UI  
- `GET /downloads/...` — Serve recorded files  
- `GET /api/resolve?url=...` — Resolve a channel/live URL to name/id/avatar  
- `GET /api/channels` — List channels  
- `POST /api/channels` — Add a channel (`{ url, title?, channel_id?, thumbnail_url? }`)  
- `DELETE /api/channels/{id}` — Remove a channel (stops watcher)  
- `GET /api/status` — Current per‑channel status (live/recording/ETA/filename)  
- `PATCH /api/channels/{id}` — `{ record: true|false }`: record every stream, or only chosen ones  
- `GET /api/now` — Live streams and whether each is being recorded  
- `POST /api/now/{channel}/{video}/stop?keep=true|false` — Stop a recording, keeping or deleting what was saved  
- `POST /api/now/{channel}/{video}/record` — Record a live stream (again)  
- `GET /api/library` — Recordings, unfinished recordings, and what could be deleted because it is still public  
- `POST /api/cleanup` — `{ paths: [...], force: [...] }`: delete `paths` that YouTube shows as public when asked again, and `force` without asking; `GET` for progress, `POST /api/cleanup/cancel` while it is checking  
- `POST /api/unfinished/{video}/rescue`, `DELETE /api/unfinished/{video}` — Make a broken-off recording playable, or delete it  
- `GET /api/recordings?channel_id=...` — List recordings  
- `DELETE /api/recordings?path=...` — Delete a recording by relative path  
- `GET /api/logs?channel_id=...` — Recent per‑channel log lines  
- `GET /api/metrics` — Lightweight status metrics  
- `GET /healthz` — Health check for load balancers and uptime monitors

---

## yt-dlp

Updated when the container starts and then daily, waiting for recordings to end. `GET /api/status` shows the version and the last update.

---

## Tests

`pip install fastapi 'uvicorn[standard]' pytest httpx && python -m pytest tests` (needs `ffmpeg`; `tests/bin/yt-dlp` stands in for YouTube).

---

## Notes

- Only “live now” broadcasts are recorded.
- After a successful recording ends, YT‑FOMO briefly re‑checks to catch immediate restarts.
- Audio and video are merged on completion into a single `.mkv`.
- The recording backend auto‑updates after each success and once per day to stay compatible.
- There is no built‑in authentication; use a reverse proxy if you expose this publicly.

---

## Disclaimer from Daryl

Everything above has been written and developed by AI. This is a fully vibe-coded app. Take that for what it is, means different things to different people.
I had a need, and a dream. I started with ChatGPT. Got a working Dockerfile, bash script and docker compose yaml. It worked but had no gui and would only work with one channel per container.
I then turned to Cursor and gpt-5 in particular, continuing to vibe-code focussing on a web UI. Cursor invariably converted the script to python and built the frontend. I made sure it kept all the original functionality.

If you find any issues, by all means let me know. If you have any feature requests that I agree with, I'll be happy to vibe-code some more.
If you want to fork this and enhance it yourself, please do.
This would not exist without yt-dlp or ffmpeg so thanks to those repos

---

## License

MIT — contributions welcome.


