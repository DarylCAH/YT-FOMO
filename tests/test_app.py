import importlib, json, os, subprocess, sys, time
import pytest
from fastapi.testclient import TestClient

HERE = os.path.dirname(__file__)
ID = "abcdefghij1"


@pytest.fixture
def env(tmp_path, monkeypatch):
	out, data, fake = tmp_path / "out", tmp_path / "data", tmp_path / "fake"
	for d in (out, data, fake):
		d.mkdir()
	(data / "channels.json").write_text(json.dumps({"channels": [{"id": "c1", "url": "https://www.youtube.com/@x", "title": "Nik & Isaac", "channel_id": "UC1"}]}))
	for k, v in {"OUTPUT_DIR": out, "DATA_DIR": data, "FAKE": fake, "PATH": f"{HERE}/bin:{os.environ['PATH']}", "GOTIFY_URL": "", "INTERVAL_SECONDS": "10"}.items():
		monkeypatch.setenv(k, str(v))
	set_state(fake, live=False)
	for m in [m for m in sys.modules if m.startswith("app")]:
		del sys.modules[m]
	sys.path.insert(0, os.path.dirname(HERE))
	main = importlib.import_module("app.main")
	monkeypatch.setattr(main.library, "run_checks", lambda: None)
	class E: pass
	e = E(); e.main, e.out, e.fake, e.lib = main, out, fake, main.library
	e.folder = out / "Nik_Isaac"
	e.client = TestClient(main.app)
	yield e
	for w in list(main.watch._watchers.values()):
		w.stop()


def set_state(fake, **kw):
	p = fake / "state.json"
	s = json.loads(p.read_text()) if p.exists() else {"id": ID, "title": "It's #1 ｜ (wack？)", "live": False, "videos": {}}
	s.update(kw)
	t = fake / "new"; t.write_text(json.dumps(s)); os.replace(t, p)


def until(fn, secs=15):
	end = time.time() + secs
	while time.time() < end:
		v = fn()
		if v:
			return v
		time.sleep(.05)
	raise AssertionError("timed out")


def state(e):
	n = e.client.get("/api/now").json()["now"]
	return n[0]["state"] if n else "none"


def video(e, name, age_h=48, size=None):
	e.folder.mkdir(exist_ok=True)
	p = e.folder / name
	subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x64:d=2", str(p)], check=True)
	t = time.time() - age_h * 3600
	os.utime(p, (t, t))
	return p


NAME = f"20261214_SCAWY #1 GAME (wack？)_{ID}.mkv"


def test_old_recordings_are_listed_and_download_and_delete_work(env):
	p = video(env, NAME, age_h=9000)
	(env.folder / f"20261214_SCAWY #1 GAME (wack？)_{ID}.f299.mkv.part-Frag3.part").write_text("x")
	r = env.client.get("/api/recordings").json()
	assert len(r) == 1 and r[0]["channel"] == "Nik & Isaac" and r[0]["title"] == "SCAWY #1 GAME (wack?)" and r[0]["date"] == "2026-12-14"
	from urllib.parse import quote
	assert env.client.get("/downloads/" + quote(r[0]["path"])).status_code == 200
	assert env.client.delete("/api/recordings", params={"path": r[0]["path"]}).status_code == 200
	assert not p.exists() and list(env.folder.iterdir()) == []


@pytest.mark.parametrize("path", ["../data/channels.json", "/etc/hosts", "Nik_Isaac", "../data/library.json", "nope.mkv"])
def test_delete_stays_inside_the_recordings(env, path):
	env.folder.mkdir()
	assert env.client.delete("/api/recordings", params={"path": path}).status_code == 404


def test_stop_and_keep_then_record_again_keeps_both(env):
	with env.client:
		set_state(env.fake, live=True); env.main.watch.get("c1").wake()
		until(lambda: state(env) == "recording" and list(env.folder.glob("*.f140.mkv.part")))
		until(lambda: env.client.get("/api/now").json()["now"][0]["size"])
		assert env.client.get("/api/library").json()["unfinished"] == []
		assert env.client.post(f"/api/now/c1/zzzzzzzzzzz/stop").status_code == 409
		time.sleep(.5)
		assert env.client.post(f"/api/now/c1/{ID}/stop?keep=true").status_code == 200
		until(lambda: state(env) == "stopped")
		assert len(env.client.get("/api/recordings").json()) == 1
		env.main.watch.get("c1").wake(); time.sleep(1)
		assert state(env) == "stopped" and len((env.fake / "starts").read_text().splitlines()) == 1
		assert env.client.post(f"/api/now/c1/{ID}/record").status_code == 200
		until(lambda: state(env) == "recording" and list(env.folder.glob("*.f140.mkv.part"))); time.sleep(.5)
		set_state(env.fake, live=False)
		until(lambda: len(env.client.get("/api/recordings").json()) == 2 and state(env) == "none")
		assert sorted(r["take"] for r in env.client.get("/api/recordings").json()) == ["", ".take1"]


def test_stop_and_delete_leaves_nothing_and_does_not_restart(env):
	with env.client:
		set_state(env.fake, live=True); env.main.watch.get("c1").wake()
		until(lambda: state(env) == "recording" and list(env.folder.glob("*.f140.mkv.part")))
		assert env.client.post(f"/api/now/c1/{ID}/stop?keep=false").status_code == 200
		until(lambda: state(env) == "stopped")
		assert list(env.folder.iterdir()) == []
		env.main.watch.get("c1").wake(); time.sleep(1)
		assert state(env) == "stopped" and list(env.folder.iterdir()) == []


def test_channel_set_to_ask_only_records_when_told(env):
	with env.client:
		assert env.client.patch("/api/channels/c1", json={"record": False}).json()["record"] is False
		set_state(env.fake, live=True); env.main.watch.get("c1").wake()
		until(lambda: state(env) == "live")
		assert not (env.fake / "starts").exists()
		env.client.post(f"/api/now/c1/{ID}/record")
		until(lambda: state(env) == "recording")
	assert env.main.store.get("c1").record is False


def test_broken_off_recording_can_be_made_playable(env):
	with env.client:
		set_state(env.fake, live=True, no_merge=True); env.main.watch.get("c1").wake()
		until(lambda: state(env) == "recording" and list(env.folder.glob("*Frag9.part"))); time.sleep(.3)
		assert env.client.post(f"/api/unfinished/{ID}/rescue").status_code == 409
		set_state(env.fake, live=False)
		until(lambda: env.client.get("/api/library").json()["unfinished"])
		until(lambda: state(env) == "none" or (env.main.watch.get("c1").wake() or False))
		assert env.client.post(f"/api/unfinished/{ID}/rescue").status_code == 200
		until(lambda: env.client.get("/api/recordings").json())
		assert [p.suffix for p in env.folder.iterdir()] == [".mkv"]
		assert set(env.main.library and __import__("app.library").library.probe_file(str(next(env.folder.iterdir())))["kinds"]) == {"video", "audio"}


def test_failed_rescue_keeps_the_parts(env):
	env.folder.mkdir()
	(env.folder / f"20261126_X_{ID}.f299.mkv.part").write_text("not a video")
	assert env.lib.rescue(ID) is False
	assert len(list(env.folder.iterdir())) == 1 and env.client.get("/api/library").json()["unfinished"][0]["rescue"] == "failed"


def test_cleanup_deletes_only_what_is_public_right_now(env):
	ids = {k: (k * 11)[:11] for k in "abcd"}
	files = {k: video(env, f"20261210_{k}_{v}.mkv", age_h=2 if k == "d" else 48) for k, v in ids.items()}
	set_state(env.fake, videos={v: "public" for v in ids.values()})
	for r in env.client.get("/api/recordings").json():
		env.lib.check(r)
	L = env.client.get("/api/library").json()
	assert L["spare"]["count"] == 3  # d ended two hours ago
	assert L["recordings"][0]["title"] == "Proper title # 1 | part" and L["recordings"][0]["duration"] == 2 and L["recordings"][0]["thumb"]
	assert files["a"].with_suffix(".nfo").exists() and files["a"].with_suffix(".jpg").exists()
	# since the check, one went members-only and one cannot be reached
	set_state(env.fake, videos={ids["a"]: "public", ids["b"]: "subscriber_only", ids["c"]: "ERROR: Sign in to confirm you're not a bot", ids["d"]: "public"})
	paths = [r["path"] for r in L["recordings"]]
	assert env.client.post("/api/cleanup", json={"paths": paths + ["../x.mkv"]}).status_code == 200
	c = until(lambda: (lambda c: c if not c["running"] else None)(env.client.get("/api/cleanup").json()))
	assert [k for k in files if files[k].exists()] == ["b", "c"] and len(c["results"]) == 5  # d is not suggested yet, but was chosen by hand
	assert not files["a"].with_suffix(".jpg").exists()
	assert c["phase"] == "deleting" and c["deleted"] == c["to_delete"] == 2
	# chosen whatever YouTube says: no check, both go
	left = [r["path"] for r in env.client.get("/api/library").json()["recordings"]]
	env.client.post("/api/cleanup", json={"paths": left, "force": left})
	c = until(lambda: (lambda c: c if not c["running"] else None)(env.client.get("/api/cleanup").json()))
	assert c["to_check"] == 0 and c["deleted"] == 2 and not any(f.exists() for f in files.values())


def test_cancelling_during_the_checks_deletes_nothing(env, monkeypatch):
	import threading
	files = [video(env, f"20261210_{k}_{(k * 11)[:11]}.mkv", age_h=48) for k in "ab"]
	paths = [r["path"] for r in env.client.get("/api/recordings").json()]
	begun, go = threading.Event(), threading.Event()
	monkeypatch.setattr(env.lib, "check", lambda r: (begun.set(), go.wait(10), "public")[2])
	assert env.client.post("/api/cleanup/cancel").status_code == 409
	env.client.post("/api/cleanup", json={"paths": paths})
	assert begun.wait(5) and env.client.post("/api/cleanup/cancel").status_code == 200
	go.set()
	c = until(lambda: (lambda c: c if not c["running"] else None)(env.client.get("/api/cleanup").json()))
	assert c["cancelled"] and c["deleted"] == 0 and all(f.exists() for f in files)


@pytest.mark.parametrize("code,out,err,want", [
	(0, "public|was_live|x|t", "", "public"), (0, "subscriber_only|was_live|x|t", "", "members"), (0, "NA|NA|NA|NA", "", "unknown"),
	(1, "", "ERROR: [youtube] x: Private video. Sign in if you've been granted access", "private"),
	(1, "", "ERROR: [youtube] x: Join this channel to get access to members-only content", "members"),
	(1, "", "ERROR: [youtube] aaaaaaaaaaa: This video is unavailable", "gone"),
	(1, "", "ERROR: Video unavailable. This content isn’t available, try again later.", "unknown"),
	(1, "", "ERROR: Sign in to confirm you’re not a bot", "unknown"), (1, "", "ERROR: Unable to download API page: timed out", "unknown"),
])
def test_only_a_clear_answer_counts(env, code, out, err, want):
	from app.library import classify
	assert classify(code, out, err) == want


def test_channel_picture_is_the_square_one():
	from app.library import avatar_url
	assert avatar_url([{"url": "a", "width": 900, "height": 900}, {"url": "banner", "width": 2560, "height": 424}]) == "a"
	assert avatar_url([{"url": "b", "id": "banner_uncropped"}, {"url": "a", "id": "avatar_uncropped"}]) == "a"
	assert avatar_url(None) is None


def test_opening_the_page_asks_again_only_after_the_threshold(env):
	now = time.time()
	ids = {k: (k * 11)[:11] for k in "abc"}
	for k, v in ids.items():
		video(env, f"20261210_{k}_{v}.mkv")
	def facts(v, availability, hours):
		name = next(p.name for p in env.folder.glob(f"*{v}.mkv"))
		env.lib.update(v, availability=availability, checked_at=int(now - hours * 3600), tried_at=int(now - hours * 3600), durations={name: 2})
	facts(ids["a"], "public", 4); facts(ids["b"], "public", 2); facts(ids["c"], "members", 10)
	assert env.lib.next_due() is None  # nobody is looking: once a day is enough
	for _ in range(3):
		env.client.get("/api/library")
	assert env.lib.next_due()["video_id"] == ids["a"]
	set_state(env.fake, videos={ids["a"]: "subscriber_only"})
	assert env.lib.check(env.lib.next_due()) == "members"
	assert env.lib.next_due() is None  # b was asked two hours ago, c is already lost
	facts(ids["c"], "members", 21)
	assert env.lib.next_due()["video_id"] == ids["c"]


def test_ytdlp_updates_when_nothing_records_and_says_when_it_fails(env):
	env.main.watch.start_for_channel(env.main.store.list_channels()[0])
	w = env.main.watch
	assert w.update_ytdlp() and "yt-dlp[default]" in (env.fake / "pip").read_text()
	st = until(lambda: w.list_statuses())[0]
	st.progress.is_recording = True
	(env.fake / "pip").unlink()
	assert not w.update_ytdlp() and not (env.fake / "pip").exists()
	st.progress.is_recording = False
	(env.fake / "pip-fails").write_text("")
	assert not w.update_ytdlp()
	y = env.client.get("/api/status").json()["yt_dlp"]
	assert "no network" in y["error"] and y["checked_at"]
