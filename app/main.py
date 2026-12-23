import os
import subprocess
import json
from typing import List, Optional, Dict, Any
import time
import threading

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, AnyHttpUrl

from .library import VIDEO_ID, Library, avatar_url
from .models import Channel, generate_id
from .storage import ChannelStore
from .watcher import WatchManager, channel_folder


APP_TITLE = "YT-FOMO"

OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "/downloads")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
INTERVAL_SECONDS = int(os.environ.get("INTERVAL_SECONDS", "60"))
# A recording this new is never suggested for deletion: channels often hide a stream some hours after it ends
CLEANUP_MIN_AGE_HOURS = int(os.environ.get("CLEANUP_MIN_AGE_HOURS", "24") or "24")

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

store = ChannelStore(DATA_DIR)
library = Library(OUTPUT_DIR, DATA_DIR, CLEANUP_MIN_AGE_HOURS)
watch = WatchManager(OUTPUT_DIR, INTERVAL_SECONDS, library)
library.busy_ids = watch.recording_ids

app = FastAPI(title=APP_TITLE)

# Serve downloads and static assets
app.mount("/downloads", StaticFiles(directory=OUTPUT_DIR), name="downloads")
app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")


class ResolveResponse(BaseModel):
	title: str
	channel_id: str
	url: AnyHttpUrl
	thumbnail_url: Optional[str] = None


class AddChannelRequest(BaseModel):
	url: AnyHttpUrl
	title: Optional[str] = None
	channel_id: Optional[str] = None
	thumbnail_url: Optional[str] = None


class ChannelResponse(BaseModel):
	id: str
	url: AnyHttpUrl
	title: str
	channel_id: str
	active: bool
	thumbnail_url: Optional[str] = None
	record: bool = True
	avatar: Optional[str] = None

	@staticmethod
	def from_channel(c: Channel) -> "ChannelResponse":
		return ChannelResponse(
			id=c.id, url=c.url, title=c.title, channel_id=c.channel_id, active=c.active, thumbnail_url=c.thumbnail_url, record=c.record, avatar=library.avatar(c)
		)


def _resolve_channel_info(url: str) -> Dict[str, Any]:
	"""
	Resolve channel metadata with resilient strategy:
	1) Try fast single-json, flat playlist with short timeout
	2) Fallback to full print-json with longer timeout
	3) Retry variants of the URL (append /live, /videos) if needed
	"""
	def parse_info_from_obj(obj: Dict[str, Any]) -> Optional[Dict[str, str]]:
		title = obj.get("channel") or obj.get("uploader") or obj.get("title") or ""
		channel_id = obj.get("channel_id") or obj.get("uploader_id") or ""
		# On channel playlists, sometimes 'id' is UC... and title has channel name
		if (not channel_id) and isinstance(obj.get("id"), str) and obj.get("id", "").startswith("UC"):
			channel_id = obj["id"]
		# Try thumbnails in multiple shapes
		thumb = avatar_url(obj.get("thumbnails")) if isinstance(obj.get("thumbnails"), list) else None
		if not thumb and isinstance(obj.get("channel_thumbnails"), list) and obj["channel_thumbnails"]:
			thumbs = obj["channel_thumbnails"]
			try:
				thumb = sorted(thumbs, key=lambda t: (t.get("width", 0) or 0, t.get("height", 0) or 0))[-1].get("url")
			except Exception:
				thumb = thumbs[-1].get("url") if isinstance(thumbs[-1], dict) else None
		if not thumb and isinstance(obj.get("thumbnails"), list) and obj["thumbnails"]:
			try:
				thumb = sorted(obj["thumbnails"], key=lambda t: (t.get("width", 0) or 0, t.get("height", 0) or 0))[-1].get("url")
			except Exception:
				thumb = obj["thumbnails"][-1].get("url") if isinstance(obj["thumbnails"][-1], dict) else None
		if not thumb:
			thumb = obj.get("thumbnail")
		if title and channel_id:
			return {"title": title, "channel_id": channel_id, "thumbnail_url": thumb}
		return None

	def try_fast(u: str) -> Optional[Dict[str, str]]:
		# Fast attempt: dump single JSON of playlist/channel without fetching entries
		try:
			res = subprocess.run(
				["yt-dlp", "--dump-single-json", "--flat-playlist", "--playlist-end", "1", u],
				stdout=subprocess.PIPE,
				stderr=subprocess.DEVNULL,
				text=True,
				timeout=20,
				check=False,
			)
		except subprocess.TimeoutExpired:
			return None
		if not res.stdout.strip():
			return None
		try:
			obj = json.loads(res.stdout)
		except Exception:
			return None
		# Try top-level first
		info = parse_info_from_obj(obj)
		if info:
			return info
		# Try first entry if present
		entries = obj.get("entries") or []
		if entries:
			info = parse_info_from_obj(entries[0] or {})
			if info:
				return info
		return None

	def try_full(u: str) -> Optional[Dict[str, str]]:
		try:
			res = subprocess.run(
				["yt-dlp", "--skip-download", "--print-json", u],
				stdout=subprocess.PIPE,
				stderr=subprocess.DEVNULL,
				text=True,
				timeout=90,
				check=False,
			)
		except subprocess.TimeoutExpired:
			return None
		title = ""
		channel_id = ""
		for line in res.stdout.splitlines():
			try:
				obj = json.loads(line)
			except Exception:
				continue
			info = parse_info_from_obj(obj)
			if info:
				return info
		return None

	candidates = [url]
	if not url.rstrip("/").endswith("/live"):
		candidates.append(url.rstrip("/") + "/live")
	if not url.rstrip("/").endswith("/videos"):
		candidates.append(url.rstrip("/") + "/videos")

	for u in candidates:
		info = try_fast(u)
		if info:
			return info
	for u in candidates:
		info = try_full(u)
		if info:
			return info
	raise HTTPException(status_code=400, detail="Failed to resolve URL: unable to extract channel info")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
	# Serve the SPA
	static_dir = os.path.join(os.path.dirname(__file__), "static")
	index_path = os.path.join(static_dir, "index.html")
	if not os.path.exists(index_path):
		return HTMLResponse("<h1>UI not found</h1>", status_code=500)
	return HTMLResponse(open(index_path, "r", encoding="utf-8").read())


@app.get("/api/resolve", response_model=ResolveResponse)
def resolve(url: AnyHttpUrl) -> ResolveResponse:
	info = _resolve_channel_info(str(url))
	return ResolveResponse(title=info["title"], channel_id=info["channel_id"], url=url, thumbnail_url=info.get("thumbnail_url"))


@app.get("/api/channels", response_model=List[ChannelResponse])
def list_channels() -> List[ChannelResponse]:
	return [ChannelResponse.from_channel(c) for c in store.list_channels()]


@app.post("/api/channels", response_model=ChannelResponse)
def add_channel(body: AddChannelRequest) -> ChannelResponse:
	title = body.title
	channel_id = body.channel_id
	thumbnail_url = body.thumbnail_url
	if not title or not channel_id:
		info = _resolve_channel_info(str(body.url))
		title = title or info["title"]
		channel_id = channel_id or info["channel_id"]
		if not thumbnail_url:
			thumbnail_url = info.get("thumbnail_url")
	channel = Channel(
		id=generate_id(),
		url=str(body.url),
		title=title,
		channel_id=channel_id,
		thumbnail_url=thumbnail_url,
		active=True,
	)
	store.upsert(channel)
	# start watcher
	watch.start_for_channel(channel)
	threading.Thread(target=library.fetch_avatar, args=(channel,), daemon=True).start()
	return ChannelResponse.from_channel(channel)


@app.delete("/api/channels/{channel_id}")
def delete_channel(channel_id: str) -> Dict[str, str]:
	if not store.get(channel_id):
		raise HTTPException(status_code=404, detail="Channel not found")
	watch.stop_for_channel(channel_id)
	store.delete(channel_id)
	return {"status": "ok"}


class ChannelSettings(BaseModel):
	record: bool


@app.patch("/api/channels/{channel_id}", response_model=ChannelResponse)
def change_channel(channel_id: str, body: ChannelSettings) -> ChannelResponse:
	"""Record every stream of this channel, or only the ones someone chooses. A recording under way carries on."""
	channel = store.get(channel_id)
	if not channel:
		raise HTTPException(status_code=404, detail="Channel not found")
	channel.record = body.record
	store.upsert(channel)
	w = watch.get(channel_id)
	if w:
		w.channel.record = body.record
		w.wake()
	return ChannelResponse.from_channel(channel)


@app.get("/api/now")
def now() -> Dict[str, Any]:
	"""Streams that are live, and what is being done about each."""
	streams = []
	for s in watch.list_statuses():
		if not s.video_id or s.state == "idle":
			continue
		streams.append({
			"channel_id": s.channel.id,
			"channel": s.channel.title,
			"avatar": library.avatar(s.channel),
			"video_id": s.video_id,
			"title": s.stream_title or library.meta(s.video_id).get("title") or "",
			"thumb": f"/api/thumb/{s.video_id}" if os.path.exists(library.thumb_path(s.video_id)) else None,
			"watch_url": f"https://www.youtube.com/watch?v={s.video_id}",
			"state": s.state,
			"live_since": s.live_since,
			"size": library.recording_size(channel_folder(s.channel), s.video_id) if s.state in ("recording", "stopping") else None,
		})
	return {"now": streams}


@app.post("/api/now/{channel_id}/{video_id}/stop")
def stop_recording(channel_id: str, video_id: str, keep: bool = True) -> Dict[str, str]:
	w = watch.get(channel_id)
	if not w or not w.stop_recording(video_id, keep):
		raise HTTPException(status_code=409, detail="That stream is not being recorded")
	return {"status": "ok"}


@app.post("/api/now/{channel_id}/{video_id}/record")
def record_stream(channel_id: str, video_id: str) -> Dict[str, str]:
	w = watch.get(channel_id)
	if not w or not w.start_recording(video_id):
		raise HTTPException(status_code=409, detail="That stream is not live, or is already being recorded")
	return {"status": "ok"}


@app.get("/api/library")
def get_library() -> Dict[str, Any]:
	return library.view(store.list_channels(), channel_folder)


@app.get("/api/thumb/{video_id}")
def thumb(video_id: str) -> FileResponse:
	if not VIDEO_ID.match(video_id) or not os.path.exists(library.thumb_path(video_id)):
		raise HTTPException(status_code=404, detail="No picture")
	return FileResponse(library.thumb_path(video_id), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/avatar/{channel_id}")
def avatar(channel_id: str) -> FileResponse:
	channel = store.get(channel_id)
	if not channel or not library.avatar(channel):
		raise HTTPException(status_code=404, detail="No picture")
	return FileResponse(library.avatar_path(channel.id), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


def _idle_unfinished(video_id: str) -> Dict[str, Any]:
	if not VIDEO_ID.match(video_id) or video_id in watch.recording_ids():
		raise HTTPException(status_code=409, detail="That stream is being recorded")
	g = library.find_unfinished(video_id)
	if not g:
		raise HTTPException(status_code=404, detail="Not found")
	return g


@app.post("/api/unfinished/{video_id}/rescue")
def rescue(video_id: str) -> Dict[str, str]:
	"""Turn what was saved into a playable file. Runs in the background; the library lists the outcome."""
	_idle_unfinished(video_id)
	threading.Thread(target=library.rescue, args=(video_id,), daemon=True).start()
	return {"status": "ok"}


@app.delete("/api/unfinished/{video_id}")
def delete_unfinished(video_id: str) -> Dict[str, str]:
	g = _idle_unfinished(video_id)
	library.decide(video_id, "stop")
	library.delete_working(g["folder"], video_id)
	return {"status": "ok"}


class CleanupRequest(BaseModel):
	paths: List[str]
	force: List[str] = []


@app.post("/api/cleanup")
def start_cleanup(body: CleanupRequest) -> Dict[str, str]:
	"""Delete `paths` that YouTube shows as public when asked again now, and `force` without asking."""
	if not library.start_cleanup(body.paths, body.force):
		raise HTTPException(status_code=409, detail="Already running")
	return {"status": "ok"}


@app.post("/api/cleanup/cancel")
def cancel_cleanup() -> Dict[str, str]:
	if not library.cancel_cleanup():
		raise HTTPException(status_code=409, detail="Too late to cancel")
	return {"status": "ok"}


@app.get("/api/cleanup")
def cleanup_progress() -> Dict[str, Any]:
	return library.cleanup


@app.get("/api/status")
def status() -> Dict[str, Any]:
	statuses = watch.list_statuses()
	return {
		"channels": [s.to_dict() for s in statuses],
	}


@app.get("/api/logs")
def get_logs(channel_id: str, limit: int = 200) -> Dict[str, Any]:
	lines = watch.get_logs(channel_id, limit)
	return {"channel_id": channel_id, "lines": lines}


@app.get("/api/metrics")
def metrics() -> Dict[str, Any]:
	stats = []
	for s in watch.list_statuses():
		stats.append({
			"channel_id": s.channel.id,
			"title": s.channel.title,
			"is_live": s.is_live,
			"live_status": s.live_status,
			"last_check_at": s.last_check_at,
			"is_recording": s.progress.is_recording,
		})
	return {"channels": stats}


@app.get("/healthz")
def healthz() -> Dict[str, str]:
	return {"status": "ok"}


@app.get("/api/recordings")
def recordings(channel_id: Optional[str] = Query(default=None)) -> List[Dict[str, Any]]:
	"""Every finished recording, newest first, or one channel's."""
	if channel_id and not store.get(channel_id):
		raise HTTPException(status_code=404, detail="Channel not found")
	found = library.view(store.list_channels(), channel_folder)["recordings"]
	return [r for r in found if not channel_id or r["channel_id"] == channel_id]


@app.delete("/api/recordings")
def delete_recording(path: str) -> Dict[str, str]:
	"""Delete a recording by its relative path under OUTPUT_DIR, with its picture and title file."""
	try:
		if not library.delete_recording(path):
			raise HTTPException(status_code=404, detail="File not found")
	except OSError as e:
		raise HTTPException(status_code=500, detail=f"Delete failed: {e}")
	return {"status": "ok"}


@app.on_event("startup")
def on_start() -> None:
	# Start watchers for all active channels
	for c in store.list_channels():
		if c.active:
			watch.start_for_channel(c)

	def fetch_avatars() -> None:
		for c in store.list_channels():
			if not library.avatar(c):
				library.fetch_avatar(c)
	threading.Thread(target=fetch_avatars, daemon=True).start()
	threading.Thread(target=library.run_checks, daemon=True).start()

	# Background retention and cleanup scheduler (optional via env)
	def retention_job() -> None:
		max_days = int(os.environ.get("RETAIN_MAX_DAYS", "0") or "0")
		max_size_gb = int(os.environ.get("RETAIN_MAX_SIZE_GB", "0") or "0")
		part_age_hours = int(os.environ.get("CLEAN_PART_AGE_HOURS", "0") or "0")
		while True:
			try:
				# Cleanup orphaned *.part files
				if part_age_hours > 0:
					cutoff = time.time() - part_age_hours * 3600
					for root, _, files in os.walk(OUTPUT_DIR):
						for f in files:
							if f.endswith(".part"):
								p = os.path.join(root, f)
								try:
									if os.path.getmtime(p) < cutoff:
										os.remove(p)
								except OSError:
									pass
				# Retention by days
				if max_days > 0:
					cutoff = time.time() - max_days * 86400
					for root, _, files in os.walk(OUTPUT_DIR):
						for f in files:
							if f.lower().endswith((".mkv", ".mp4", ".webm")):
								p = os.path.join(root, f)
								try:
									if os.path.getmtime(p) < cutoff:
										os.remove(p)
								except OSError:
									pass
				# Retention by size (approximate, per channel folder)
				if max_size_gb > 0:
					max_bytes = max_size_gb * 1024 * 1024 * 1024
					for root, dirs, _ in os.walk(OUTPUT_DIR):
						# Only operate on leaf channel folders
						for d in dirs:
							folder = os.path.join(root, d)
							files = []
							for r2, _, fs in os.walk(folder):
								for f in fs:
									if f.lower().endswith((".mkv", ".mp4", ".webm")):
										p = os.path.join(r2, f)
										try:
											files.append((p, os.path.getmtime(p), os.path.getsize(p)))
										except OSError:
											pass
							total = sum(sz for _, _, sz in files)
							if total > max_bytes:
								# Delete oldest first
								files.sort(key=lambda x: x[1])  # by mtime ascending
								while total > max_bytes and files:
                                    # pop oldest
									p, _, sz = files.pop(0)
									try:
										os.remove(p)
										total -= sz
									except OSError:
										pass
				# Sleep 30 minutes between passes
				time.sleep(1800)
			except Exception:
				time.sleep(1800)
	threading.Thread(target=retention_job, daemon=True).start()

	# Daily yt-dlp update when idle (no active recordings)
	def daily_update_job() -> None:
		while True:
			try:
				# Sleep until next day boundary roughly (24h)
				time.sleep(24 * 3600)
				# Skip if any recording is active
				any_recording = any(s.progress.is_recording for s in watch.list_statuses())
				if any_recording:
					continue
				# Perform update
				subprocess.run(["pip", "install", "--no-cache-dir", "-U", "yt-dlp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
			except Exception:
				pass
	threading.Thread(target=daily_update_job, daemon=True).start()


