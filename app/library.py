"""What is on disk, what YouTube says about it, and the pictures and titles that go with it."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib import request
from xml.sax.saxutils import escape

VIDEO_EXTS = (".mkv", ".mp4", ".webm")
_STEM = re.compile(r"^(?:(?P<date>\d{8}|NA)_)?(?P<title>.*)_(?P<id>[A-Za-z0-9_-]{11})(?P<take>\.take\d+)?$", re.S)
# yt-dlp's working files: X.f299.mkv.part, X.f140.mkv.part-Frag12.part, X.f299.mkv.ytdl, X.f299.mkv, X.temp.mkv
_WORKING = re.compile(r"^(?P<stem>.*_[A-Za-z0-9_-]{11})\.(?:f[0-9A-Za-z-]+\.\w+(?:\.part(?:-Frag\d+(?:\.part)?)?|\.ytdl)?|temp\.\w+|\w+\.part|\w+\.ytdl)$", re.S)
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")

DAY = 86400


def parse_stem(stem: str) -> Optional[Dict[str, Any]]:
	m = _STEM.match(stem)
	if not m:
		return None
	date = m["date"] if m["date"] and m["date"] != "NA" else None
	return {
		"date": f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else None,
		"title": m["title"].replace("｜", "|").replace("？", "?").replace("：", ":").replace("＂", '"').replace("⧸", "/").strip(),
		"video_id": m["id"],
		"take": m["take"] or "",
	}


def scan(base: str) -> Dict[str, List[Dict[str, Any]]]:
	"""Finished recordings, and streams that only have yt-dlp's working files."""
	finished: List[Dict[str, Any]] = []
	working: Dict[tuple, Dict[str, Any]] = {}
	for root, _, files in os.walk(base):
		folder = os.path.relpath(root, base)
		for name in files:
			path = os.path.join(root, name)
			w = _WORKING.match(name)
			if w:
				info = parse_stem(w["stem"])
				if not info:
					continue
				try:
					st = os.stat(path)
				except OSError:
					continue
				g = working.setdefault((folder, info["video_id"]), {**info, "folder": folder, "stem": w["stem"], "size": 0, "mtime": 0, "files": []})
				g["size"] += st.st_size
				g["mtime"] = max(g["mtime"], int(st.st_mtime))
				g["files"].append(name)
				continue
			stem, ext = os.path.splitext(name)
			if ext.lower() not in VIDEO_EXTS:
				continue
			try:
				st = os.stat(path)
			except OSError:
				continue
			if st.st_size <= 0:
				continue
			info = parse_stem(stem) or {"date": None, "title": stem, "video_id": None, "take": ""}
			finished.append({**info, "path": os.path.relpath(path, base), "name": name, "folder": folder, "size": st.st_size, "mtime": int(st.st_mtime)})
	finished.sort(key=lambda r: r["mtime"], reverse=True)
	done = {(r["folder"], r["video_id"]) for r in finished if not r["take"]}
	unfinished = [g for k, g in working.items() if k not in done]
	unfinished.sort(key=lambda r: r["mtime"], reverse=True)
	return {"finished": finished, "unfinished": unfinished, "working": list(working.values())}


def classify(code: int, out: str, err: str) -> str:
	"""public, unlisted, members, private or gone; 'unknown' whenever YouTube did not give a clear answer."""
	if code == 0:
		value = (out.strip().splitlines() or [""])[-1].split("|")[0]
		return {"public": "public", "unlisted": "unlisted", "private": "private", "subscriber_only": "members", "premium_only": "members"}.get(value, "unknown")
	e = err.lower().replace("’", "'")
	if "try again later" in e or "not a bot" in e or "http error 429" in e:
		return "unknown"
	if "private video" in e or "video is private" in e:
		return "private"
	if "members-only" in e or "channel's members" in e or "join this channel" in e:
		return "members"
	if "removed" in e or "terminated" in e or "video is unavailable" in e or "video unavailable" in e or "no longer available" in e:
		return "gone"
	return "unknown"


def ask_youtube(video_id: str) -> Dict[str, Any]:
	try:
		p = subprocess.run(
			# Whether a video is public needs no JavaScript, and leaving it out halves the work.
			["yt-dlp", "--no-js-runtimes", "--skip-download", "--no-warnings", "--ignore-no-formats-error",
			 "--print", "%(availability)s|%(live_status)s|%(thumbnail)s|%(title)s", "--", f"https://www.youtube.com/watch?v={video_id}"],
			stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60, check=False,
		)
	except (subprocess.TimeoutExpired, OSError):
		return {"availability": "unknown"}
	res: Dict[str, Any] = {"availability": classify(p.returncode, p.stdout, p.stderr)}
	if p.returncode == 0 and p.stdout.strip():
		parts = p.stdout.strip().splitlines()[-1].split("|", 3)
		if len(parts) == 4:
			if parts[1] in ("is_live", "is_upcoming"):
				res["availability"] = "unknown"
			if parts[2].startswith("http"):
				res["thumbnail_url"] = parts[2]
			if parts[3] and parts[3] != "NA":
				res["title"] = parts[3]
	return res


def avatar_url(thumbnails: Any) -> Optional[str]:
	"""A channel's square picture. The biggest picture YouTube lists is often the banner."""
	square = [t for t in thumbnails or [] if t.get("url") and t.get("width") and t.get("width") == t.get("height")]
	if square:
		return max(square, key=lambda t: t["width"])["url"]
	return next((t["url"] for t in thumbnails or [] if t.get("id") == "avatar_uncropped" and t.get("url")), None)


class Library:
	def __init__(self, output_dir: str, data_dir: str, min_age_hours: int = 24, open_hours: float = 3):
		self.base = os.path.abspath(output_dir)
		self.thumbs = os.path.join(data_dir, "thumbs")
		self.min_age = min_age_hours * 3600
		self.open_age = open_hours * 3600
		self._opened_at = 0.0
		self._wake = threading.Event()
		self._path = os.path.join(data_dir, "library.json")
		self._lock = threading.RLock()
		# One delete, rescue or availability answer at a time.
		self.files_lock = threading.RLock()
		self._rescuing: Dict[str, str] = {}
		self.cleanup: Dict[str, Any] = {"running": False, "phase": "deleting", "total": 0, "to_check": 0, "to_delete": 0, "deleted": 0, "cancelled": False, "results": []}
		# Set by the app: the ids being recorded right now.
		self.busy_ids: Callable[[], set] = lambda: set()
		os.makedirs(self.thumbs, exist_ok=True)
		try:
			with open(self._path, encoding="utf-8") as f:
				self._data = json.load(f)
		except (OSError, ValueError):
			self._data = {}
		self._data.setdefault("videos", {})
		self._data.setdefault("decisions", {})

	# --- saved facts -------------------------------------------------------
	def _save(self) -> None:
		tmp = self._path + ".tmp"
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump(self._data, f, indent=1, ensure_ascii=False)
		os.replace(tmp, self._path)

	def meta(self, video_id: Optional[str]) -> Dict[str, Any]:
		with self._lock:
			return dict(self._data["videos"].get(video_id or "", {}))

	def update(self, video_id: str, **facts: Any) -> None:
		with self._lock:
			self._data["videos"].setdefault(video_id, {}).update({k: v for k, v in facts.items() if v is not None})
			self._save()

	def decision(self, video_id: str) -> Optional[str]:
		"""'stop' or 'record' when a person has chosen for this stream; otherwise the channel's setting applies."""
		with self._lock:
			return self._data["decisions"].get(video_id)

	def decide(self, video_id: str, what: str) -> None:
		with self._lock:
			self._data["decisions"][video_id] = what
			self._save()

	# --- lists -------------------------------------------------------------
	def view(self, channels: List[Any], folder_of: Callable[[Any], str]) -> Dict[str, Any]:
		found = scan(self.base)
		by_folder = {folder_of(c): c for c in channels}
		busy = self.busy_ids()
		now = time.time()

		def dress(r: Dict[str, Any]) -> Dict[str, Any]:
			m = self.meta(r["video_id"])
			c = by_folder.get(r["folder"])
			return {
				**{k: v for k, v in r.items() if k not in ("files", "stem", "folder")},
				"title": m.get("title") or r["title"],
				"channel": c.title if c else r["folder"].replace("_", " "),
				"channel_id": c.id if c else None,
				"avatar": self.avatar(c) if c else None,
				"thumb": f"/api/thumb/{r['video_id']}" if r["video_id"] and os.path.exists(self.thumb_path(r["video_id"])) else None,
				"watch_url": f"https://www.youtube.com/watch?v={r['video_id']}" if r["video_id"] else None,
				"availability": m.get("availability", "unknown"),
				"checked_at": m.get("checked_at"),
			}

		recordings = []
		for r in found["finished"]:
			d = dress(r)
			d["duration"] = self.meta(r["video_id"]).get("durations", {}).get(r["name"])
			d["spare"] = self._spare(d, now)
			recordings.append(d)
		unfinished = []
		for r in found["unfinished"]:
			if r["video_id"] in busy:
				continue
			d = dress(r)
			d["rescue"] = self._rescuing.get(r["video_id"])
			unfinished.append(d)
		spare = [r for r in recordings if r["spare"]]
		try:
			free = shutil.disk_usage(self.base).free
		except OSError:
			free = None
		return {"recordings": recordings, "unfinished": unfinished, "free": free,
			"spare": {"count": len(spare), "size": sum(r["size"] for r in spare), "paths": [r["path"] for r in spare]}}

	def _spare(self, r: Dict[str, Any], now: float) -> bool:
		"""Still public on a recent check, and old enough that a stream hidden soon after it ended would have gone by now."""
		return r["availability"] == "public" and now - (r["checked_at"] or 0) < 2 * DAY and now - r["mtime"] >= self.min_age

	def recording_size(self, folder: str, video_id: str) -> int:
		total = 0
		try:
			for e in os.scandir(os.path.join(self.base, folder)):
				if video_id in e.name and _WORKING.match(e.name):
					total += e.stat().st_size
		except OSError:
			pass
		return total

	def has_finished(self, folder: str, video_id: str) -> bool:
		return any(True for _ in self._finished(folder, video_id))

	def _finished(self, folder: str, video_id: str):
		full = os.path.join(self.base, folder)
		for name in os.listdir(full) if os.path.isdir(full) else []:
			stem, ext = os.path.splitext(name)
			info = parse_stem(stem) if ext.lower() in VIDEO_EXTS and not _WORKING.match(name) else None
			if info and info["video_id"] == video_id and not info["take"]:
				yield os.path.join(full, name)

	def set_aside(self, folder: str, video_id: str) -> None:
		"""Recording a stream again keeps the earlier file under a .take name."""
		with self.files_lock:
			for path in list(self._finished(folder, video_id)):
				stem, ext = os.path.splitext(path)
				n = 1
				while os.path.exists(f"{stem}.take{n}{ext}"):
					n += 1
				os.rename(path, f"{stem}.take{n}{ext}")
				for side in (".jpg", ".nfo"):
					if os.path.exists(stem + side):
						os.rename(stem + side, f"{stem}.take{n}{side}")

	# --- deleting ----------------------------------------------------------
	def resolve(self, path: str) -> Optional[str]:
		target = os.path.normpath(os.path.join(self.base, path))
		if not target.startswith(self.base + os.sep) or os.path.splitext(target)[1].lower() not in VIDEO_EXTS or not os.path.isfile(target):
			return None
		return target

	def delete_recording(self, path: str) -> bool:
		with self.files_lock:
			target = self.resolve(path)
			if not target:
				return False
			folder = os.path.relpath(os.path.dirname(target), self.base)
			stem = os.path.splitext(target)[0]
			info = parse_stem(os.path.basename(stem))
			if info:  # a stream that is still going is not recorded again because its file went
				self.decide(info["video_id"], "stop")
			os.remove(target)
			for side in (".jpg", ".nfo"):
				if os.path.exists(stem + side):
					os.remove(stem + side)
			# Scraps yt-dlp left beside the finished file go with it.
			if info and not info["take"] and info["video_id"] not in self.busy_ids():
				self.delete_working(folder, info["video_id"])
			return True

	def delete_working(self, folder: str, video_id: str) -> int:
		full = os.path.normpath(os.path.join(self.base, folder))
		if not (full + os.sep).startswith(self.base + os.sep) or not VIDEO_ID.match(video_id):
			return 0
		n = 0
		with self.files_lock:
			for name in os.listdir(full) if os.path.isdir(full) else []:
				w = _WORKING.match(name)
				info = parse_stem(w["stem"]) if w else None
				if info and info["video_id"] == video_id:
					os.remove(os.path.join(full, name))
					n += 1
		return n

	def find_unfinished(self, video_id: str) -> Optional[Dict[str, Any]]:
		return next((g for g in scan(self.base)["unfinished"] if g["video_id"] == video_id), None)

	# --- rescuing an unfinished recording ----------------------------------
	def rescue(self, video_id: str) -> bool:
		"""Join the picture and sound that were saved before a recording broke off. Keeps the working files unless the result checks out."""
		g = self.find_unfinished(video_id)
		if not g or self._rescuing.get(video_id) == "running":
			return False
		self._rescuing[video_id] = "running"
		folder = os.path.join(self.base, g["folder"])
		tracks = [os.path.join(folder, f) for f in g["files"] if re.search(r"\.f[0-9A-Za-z-]+\.\w+(\.part)?$", f)]
		tmp = os.path.join(folder, g["stem"] + ".temp.mkv")
		try:
			usable = {t: probe_file(t) for t in tracks}
			usable = {t: i for t, i in usable.items() if i.get("duration")}
			if not any("video" in i["kinds"] for i in usable.values()):
				raise RuntimeError("no readable picture track")
			cmd = ["ffmpeg", "-v", "error", "-y"]
			for t in usable:
				cmd += ["-i", t]
			for i in range(len(usable)):
				cmd += ["-map", str(i)]
			subprocess.run(cmd + ["-c", "copy", tmp], check=True, timeout=3600, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
			got = probe_file(tmp)
			want = max(i["duration"] for i in usable.values())
			kinds = set().union(*(i["kinds"] for i in usable.values()))
			if set(got.get("kinds", [])) != kinds or abs(got.get("duration", 0) - want) > max(5, want * 0.01):
				raise RuntimeError("the joined file is not complete")
			with self.files_lock:
				os.rename(tmp, os.path.join(folder, g["stem"] + ".mkv"))
				self.delete_working(g["folder"], video_id)
			self._rescuing.pop(video_id, None)
			return True
		except Exception as e:
			print(f"[library] Rescue failed for {video_id}: {e}", flush=True)
			if os.path.exists(tmp):
				os.remove(tmp)
			self._rescuing[video_id] = "failed"
			return False

	# --- pictures, lengths, titles -----------------------------------------
	def thumb_path(self, video_id: str) -> str:
		return os.path.join(self.thumbs, f"{video_id}.jpg")

	def avatar_path(self, channel_id: str) -> str:
		return os.path.join(self.thumbs, f"channel-{channel_id}.jpg")

	def avatar(self, channel: Any) -> Optional[str]:
		return f"/api/avatar/{channel.id}" if os.path.exists(self.avatar_path(channel.id)) else None

	def fetch_avatar(self, channel: Any) -> None:
		url = channel.thumbnail_url
		try:
			p = subprocess.run(["yt-dlp", "--dump-single-json", "--flat-playlist", "--playlist-end", "1", "--no-warnings", channel.url],
				stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=60, check=False)
			url = avatar_url(json.loads(p.stdout).get("thumbnails")) or url
		except (subprocess.TimeoutExpired, ValueError, OSError):
			pass
		self._fetch(url, self.avatar_path(channel.id))

	def fetch_thumb(self, video_id: str, url: Optional[str]) -> bool:
		return bool(VIDEO_ID.match(video_id)) and self._fetch(url, self.thumb_path(video_id))

	def _fetch(self, url: Optional[str], dest: str) -> bool:
		if not url:
			return False
		tmp = dest + ".new"
		try:
			with request.urlopen(url, timeout=20) as r, open(tmp, "wb") as f:
				shutil.copyfileobj(r, f)
			with open(tmp, "rb") as f:
				head = f.read(2)
			if head != b"\xff\xd8":  # live streams often offer webp; keep one format that every player reads
				subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", tmp, "-f", "mjpeg", "-frames:v", "1", tmp + "2"], check=True, timeout=60)
				os.replace(tmp + "2", tmp)
			os.replace(tmp, dest)
			return True
		except Exception:
			for t in (tmp, tmp + "2"):
				if os.path.exists(t):
					os.remove(t)
			return False

	def grab_frame(self, video_id: str, path: str, duration: float) -> None:
		tmp = self.thumb_path(video_id) + ".new"
		try:
			subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(int(duration * 0.2)), "-i", path, "-frames:v", "1", "-vf", "scale=1280:-2", "-f", "mjpeg", tmp], check=True, timeout=120)
			os.replace(tmp, self.thumb_path(video_id))
		except Exception:
			if os.path.exists(tmp):
				os.remove(tmp)

	def check(self, r: Dict[str, Any]) -> str:
		"""Ask YouTube about one recording and fill in anything missing. Returns the fresh answer."""
		vid = r["video_id"]
		answer = ask_youtube(vid)
		if answer["availability"] != "unknown":
			self.update(vid, availability=answer["availability"], checked_at=int(time.time()))
		self.update(vid, tried_at=int(time.time()), title=answer.get("title"))
		if not os.path.exists(self.thumb_path(vid)):
			self.fetch_thumb(vid, answer.get("thumbnail_url"))
		self.complete(r)
		return answer["availability"]

	def complete(self, r: Dict[str, Any]) -> None:
		path = os.path.join(self.base, r["path"])
		vid = r["video_id"]
		m = self.meta(vid)
		lengths = m.get("durations", {})
		if r["name"] not in lengths:
			d = probe_file(path).get("duration")
			if d:
				lengths = {**lengths, r["name"]: int(d)}
				self.update(vid, durations=lengths)
		if not os.path.exists(self.thumb_path(vid)) and lengths.get(r["name"]):
			self.grab_frame(vid, path, lengths[r["name"]])
		# A picture and a title beside the file, for media servers.
		stem = os.path.splitext(path)[0]
		with self.files_lock:
			if not os.path.exists(path):
				return
			if os.path.exists(self.thumb_path(vid)) and not os.path.exists(stem + ".jpg"):
				shutil.copyfile(self.thumb_path(vid), stem + ".jpg")
			if not os.path.exists(stem + ".nfo"):
				title = m.get("title") or r["title"]
				day = r["date"] or time.strftime("%Y-%m-%d", time.localtime(r["mtime"]))
				with open(stem + ".nfo", "w", encoding="utf-8") as f:
					f.write('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<movie>\n'
						f"  <title>{escape(title)}</title>\n  <studio>{escape(os.path.dirname(r['path']).replace('_', ' '))}</studio>\n"
						f"  <premiered>{day}</premiered>\n  <year>{day[:4]}</year>\n  <uniqueid type=\"youtube\">{vid}</uniqueid>\n</movie>\n")

	def opened(self) -> None:
		"""Someone is looking at the list, so answers may be only `open_age` old. A page asks every few seconds while it is open."""
		new = not self.watched()
		self._opened_at = time.time()
		if new:
			self._wake.set()

	def watched(self) -> bool:
		return time.time() - self._opened_at < 60

	def next_due(self) -> Optional[Dict[str, Any]]:
		"""The recording whose answer is oldest, if any is too old. A failed attempt waits an hour."""
		now = time.time()
		watched = self.watched()
		due = []
		for r in scan(self.base)["finished"]:
			if not r["video_id"] or r["video_id"] in self.busy_ids():
				continue
			m = self.meta(r["video_id"])
			incomplete = r["name"] not in m.get("durations", {})
			if now - m.get("tried_at", 0) < 3600:
				continue
			# Those already lost to the public are not worth asking about again within the day.
			limit = self.open_age if watched and m.get("availability") not in ("members", "private", "gone") else 20 * 3600
			if now - m.get("checked_at", 0) > limit or incomplete:
				due.append((m.get("checked_at", 0), r))
		return min(due, key=lambda x: x[0])[1] if due else None

	def run_checks(self, pause: int = 20) -> None:
		while True:
			self._wake.clear()
			wait = 120
			try:
				r = self.next_due() if not self.cleanup["running"] else None
				if r:
					self.check(r)
					wait = 1 if self.watched() else pause
			except Exception as e:
				print(f"[library] Check failed: {e}", flush=True)
			self._wake.wait(wait)

	# --- freeing space -----------------------------------------------------
	def start_cleanup(self, paths: List[str], force: List[str]) -> bool:
		"""Delete `paths` that YouTube says are public right now, and `force` whatever it says."""
		force = list(dict.fromkeys(force))
		paths = [p for p in dict.fromkeys(paths) if p not in force]
		with self._lock:
			if self.cleanup["running"]:
				return False
			self.cleanup = {"running": True, "phase": "checking" if paths else "deleting", "total": len(paths) + len(force), "to_check": len(paths),
				"to_delete": 0, "deleted": 0, "cancelled": False, "results": []}
		threading.Thread(target=self._clean, args=(paths, force), daemon=True).start()
		return True

	def cancel_cleanup(self) -> bool:
		"""Works until the first file is deleted."""
		with self._lock:
			if not self.cleanup["running"] or self.cleanup["phase"] != "checking":
				return False
			self.cleanup["cancelled"] = True
			return True

	def _clean(self, paths: List[str], force: List[str]) -> None:
		"""Every check comes first, so cancelling during the checks deletes nothing."""
		c = self.cleanup
		try:
			listed = {r["path"]: r for r in scan(self.base)["finished"]}
			going = []
			for p in paths + force:
				if c["cancelled"]:
					return
				r = listed.get(p)
				if not r:
					c["results"].append({"path": p, "deleted": False, "why": "missing"})
					continue
				why = "chosen" if p in force else self.check(r) if r["video_id"] else "unknown"
				row = {"path": p, "title": self.meta(r["video_id"]).get("title") or r["title"], "size": r["size"], "deleted": False, "why": why}
				c["results"].append(row)
				if why in ("public", "chosen"):
					going.append(row)
			with self._lock:
				if c["cancelled"]:
					return
				c["phase"], c["to_delete"] = "deleting", len(going)
			for row in going:
				try:
					row["deleted"] = bool(self.delete_recording(row["path"]))
				except OSError as e:
					print(f"[library] Could not delete {row['path']}: {e}", flush=True)
				if row["deleted"]:
					c["deleted"] += 1
				else:
					row["why"] = "failed"
		finally:
			c["running"] = False


def probe_file(path: str) -> Dict[str, Any]:
	try:
		p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", path],
			stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=120, check=False)
		o = json.loads(p.stdout or "{}")
		return {"duration": float(o.get("format", {}).get("duration") or 0), "kinds": [s["codec_type"] for s in o.get("streams", []) if s.get("codec_type") in ("video", "audio")]}
	except (subprocess.TimeoutExpired, ValueError, OSError):
		return {}
