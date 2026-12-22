(function () {
	const $ = (s) => document.querySelector(s);
	const state = { library: null, now: [], channels: [], channel: "", search: "" };

	/** Build an element. Text is always set as text, never as markup. */
	function el(tag, props = {}, ...kids) {
		const n = document.createElement(tag);
		for (const [k, v] of Object.entries(props)) {
			if (v === null || v === undefined || v === false) continue;
			if (k === "class") n.className = v;
			else if (k === "on") for (const [e, f] of Object.entries(v)) n.addEventListener(e, f);
			else if (v === true) n.setAttribute(k, "");
			else n.setAttribute(k, v);
		}
		n.append(...kids.flat().filter((x) => x !== null && x !== undefined && x !== false));
		return n;
	}

	async function api(path, method = "GET", body) {
		const res = await fetch(path, { method, headers: body ? { "content-type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
		if (!res.ok) {
			let m = res.statusText;
			try { m = (await res.json()).detail || m; } catch (_) { /* no detail given */ }
			throw new Error(m);
		}
		return res.json();
	}

	const fileUrl = (path) => "/downloads/" + path.split("/").map(encodeURIComponent).join("/");

	function bytes(n) {
		if (n === null || n === undefined) return "";
		const u = ["B", "KB", "MB", "GB", "TB"];
		let i = 0;
		while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
		return `${n.toFixed(n < 10 && i > 1 ? 1 : 0)} ${u[i]}`;
	}
	function length(s) {
		if (!s) return "";
		const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
		return h ? `${h} h ${String(m).padStart(2, "0")} m` : `${m} m`;
	}
	function day(r) {
		const d = r.date ? new Date(r.date + "T12:00:00") : new Date(r.mtime * 1000);
		return d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
	}
	function ago(t) {
		if (!t) return "";
		const h = Math.floor((Date.now() / 1000 - t) / 3600);
		return h < 1 ? "checked within the hour" : h < 48 ? `checked ${h} h ago` : `checked ${Math.floor(h / 24)} days ago`;
	}

	const AVAILABILITY = {
		public: ["Public on YouTube", "pub"], unlisted: ["Unlisted on YouTube", ""], members: ["Members only now", "gone"],
		private: ["Private now", "gone"], gone: ["Gone from YouTube", "gone"], unknown: ["YouTube not checked yet", ""],
	};
	const STATES = { recording: ["Recording", "rec"], stopping: ["Finishing the file", "rec"], live: ["Live, not recording", "live"], stopped: ["Recording stopped", ""], saved: ["Saved", "live"] };

	const picture = (src, cls = "thumb") => src ? el("img", { class: cls, src, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : el("div", { class: `${cls} placeholder` });
	const chip = (text, cls = "", title) => el("span", { class: `chip ${cls}`, title }, el("span", { class: "dot" }), text);
	const button = (text, cls, fn) => el("button", { type: "button", class: `small ${cls}`, on: { click: fn } }, text);
	const who = (r) => el("div", { class: "who" }, picture(r.avatar, "avatar mini"), el("span", {}, r.channel));

	/** A question with named answers. Resolves to the chosen value, or null. */
	function ask(title, body, answers) {
		const d = $("#ask");
		$("#askTitle").textContent = title;
		$("#askBody").replaceChildren(...[body].flat());
		return new Promise((done) => {
			let picked = null;
			const cancel = button("Cancel", "secondary", () => d.close());
			$("#askButtons").replaceChildren(cancel, ...answers.map(([text, value, cls]) => button(text, cls || "", () => { picked = value; d.close(); })));
			d.addEventListener("close", () => done(picked), { once: true });
			d.showModal();
			cancel.focus();
		});
	}
	const say = (text) => el("p", {}, text);

	async function act(fn) {
		try { await fn(); } catch (e) { await ask("That did not work", say(e.message), []); }
		await Promise.all([refreshNow(), refreshLibrary()]).catch(() => {});
	}

	function renderNow() {
		$("#nowSection").hidden = !state.now.length;
		$("#now").replaceChildren(...state.now.map((s) => {
			const [label, cls] = STATES[s.state] || [s.state, ""];
			const path = `/api/now/${s.channel_id}/${s.video_id}`;
			const since = s.live_since ? `live for ${length(Date.now() / 1000 - s.live_since) || "0 m"}` : "";
			return el("article", { class: `live-card ${s.state === "recording" ? "is-rec" : ""}` },
				picture(s.thumb),
				el("div", { class: "body" }, who(s), el("h3", {}, s.title),
					el("div", { class: "meta" }, chip(label, cls), el("span", { class: "mono muted small" }, [since, s.size ? `${bytes(s.size)} saved` : ""].filter(Boolean).join(" · "))),
					el("div", { class: "row" },
						el("a", { class: "button small", href: s.watch_url, target: "_blank", rel: "noreferrer" }, "Watch live"),
						s.state === "recording" && button("Stop recording", "danger", async () => {
							const a = await ask("Stop recording?", say(`${s.channel}: ${s.title}`), [["Stop and delete", "delete", "danger"], ["Stop and keep", "keep"]]);
							if (a) act(() => api(`${path}/stop?keep=${a === "keep"}`, "POST"));
						}),
						["live", "stopped", "saved"].includes(s.state) && button(s.state === "live" ? "Record" : "Record again", "secondary", () => act(() => api(`${path}/record`, "POST"))))));
		}));
	}

	function card(r) {
		const [text, cls] = AVAILABILITY[r.availability] || AVAILABILITY.unknown;
		return el("article", { class: "rec-card" },
			el("a", { class: "shot", href: fileUrl(r.path), "aria-label": `Play ${r.title}` }, picture(r.thumb), r.duration && el("span", { class: "len" }, length(r.duration))),
			el("div", { class: "body" }, who(r), el("h3", { title: r.title }, r.title),
				el("div", { class: "mono muted small" }, `${day(r)} · ${bytes(r.size)}${r.take ? " · earlier copy" : ""}`),
				el("div", { class: "meta" }, chip(text, cls, ago(r.checked_at))),
				el("div", { class: "row" },
					el("a", { class: "button small", href: fileUrl(r.path), download: r.name }, "Download"),
					r.watch_url && el("a", { class: "button small secondary", href: r.watch_url, target: "_blank", rel: "noreferrer" }, "YouTube"),
					button("Delete", "danger", async () => {
						const a = await ask("Delete this recording?", [say(`${r.channel}: ${r.title}`), say(`${day(r)}, ${bytes(r.size)}. ${text}.`)], [["Delete", "yes", "danger"]]);
						if (a) act(() => api(`/api/recordings?path=${encodeURIComponent(r.path)}`, "DELETE"));
					}))));
	}

	function renderLibrary() {
		const L = state.library;
		if (!L) return;
		const words = state.search.toLowerCase().split(/\s+/).filter(Boolean);
		const shown = L.recordings.filter((r) => (!state.channel || r.channel === state.channel) && words.every((w) => `${r.title} ${r.channel}`.toLowerCase().includes(w)));
		$("#recordings").replaceChildren(...shown.map(card));
		$("#empty").hidden = shown.length > 0;
		$("#totals").textContent = `${shown.length} · ${bytes(shown.reduce((a, r) => a + r.size, 0))}${L.free ? ` · ${bytes(L.free)} free` : ""}`;

		const names = [...new Set(L.recordings.map((r) => r.channel))].sort();
		if (state.channel && !names.includes(state.channel)) state.channel = "";
		$("#channelFilter").replaceChildren(...["", ...names].map((n) => el("button", { type: "button", class: "pill", "aria-pressed": String(state.channel === n), on: { click: () => { state.channel = n; renderLibrary(); } } }, n || "All")));

		$("#spareSection").hidden = !L.spare.count;
		$("#spareTitle").textContent = `Free up ${bytes(L.spare.size)}`;
		$("#spareText").textContent = `${L.spare.count} ${L.spare.count === 1 ? "recording is" : "recordings are"} still public on YouTube.`;

		$("#unfinishedSection").hidden = !L.unfinished.length;
		$("#unfinished").replaceChildren(...L.unfinished.map((r) => el("article", { class: "rec-card" },
			el("div", { class: "body" }, who(r), el("h3", {}, r.title),
				el("div", { class: "mono muted small" }, `${day(r)} · ${bytes(r.size)}`),
				r.rescue === "failed" && el("p", { class: "small warn" }, "The saved parts could not be joined. They are still here."),
				el("div", { class: "row" },
					r.rescue === "running" ? chip("Joining the saved parts", "rec") : button("Make it playable", "", () => act(() => api(`/api/unfinished/${r.video_id}/rescue`, "POST"))),
					r.rescue !== "running" && button("Delete", "danger", async () => {
						if (await ask("Delete this unfinished recording?", [say(`${r.channel}: ${r.title}`), say(bytes(r.size))], [["Delete", "yes", "danger"]])) act(() => api(`/api/unfinished/${r.video_id}`, "DELETE"));
					}))))));
	}

	async function chooseSpare() {
		const list = state.library.recordings.filter((r) => r.spare);
		const boxes = list.map((r) => {
			const box = el("input", { type: "checkbox", value: r.path, checked: true });
			return el("label", { class: "pick" }, box, el("span", {}, el("strong", {}, r.title), el("span", { class: "mono muted small" }, `${r.channel} · ${day(r)} · ${bytes(r.size)} · ${ago(r.checked_at)}`)));
		});
		const total = el("p", { class: "mono" });
		const picked = () => boxes.map((b) => b.querySelector("input")).filter((i) => i.checked).map((i) => i.value);
		const count = () => { const p = picked(); total.textContent = `${p.length} chosen · ${bytes(list.filter((r) => p.includes(r.path)).reduce((a, r) => a + r.size, 0))}`; };
		const box = el("div", { class: "picks", on: { change: count } }, boxes);
		count();
		const a = await ask("Delete recordings that are still public", [say("Each one is checked again first, and kept if it is no longer public."), box, total], [["Delete chosen", "yes", "danger"]]);
		const paths = picked();
		if (!a || !paths.length) return;
		await act(() => api("/api/cleanup", "POST", { paths }));
		followCleanup();
	}

	async function followCleanup() {
		let c = await api("/api/cleanup");
		while (c.running) {
			$("#spareOpen").disabled = true;
			$("#spareOpen").textContent = `Checking ${c.results.length + 1} of ${c.total}`;
			await new Promise((r) => setTimeout(r, 1500));
			c = await api("/api/cleanup");
		}
		$("#spareOpen").disabled = false;
		$("#spareOpen").textContent = "Choose what to delete";
		await refreshLibrary();
		const gone = c.results.filter((r) => r.deleted), kept = c.results.filter((r) => !r.deleted);
		if (c.results.length) await ask(`${bytes(gone.reduce((a, r) => a + r.size, 0))} freed`, [say(`${gone.length} deleted.`), ...kept.map((r) => say(`Kept: ${r.title || r.path} (${(AVAILABILITY[r.why] || ["not found"])[0].toLowerCase()})`))], []);
	}

	function renderChannels() {
		$("#channels").replaceChildren(...state.channels.map((c) => el("div", { class: "channel" },
			picture(c.avatar, "avatar"),
			el("a", { class: "title", href: c.url, target: "_blank", rel: "noreferrer" }, c.title || c.channel_id),
			el("label", { class: "switch" }, el("input", { type: "checkbox", checked: c.record, on: { change: (e) => { const record = e.target.checked; act(async () => { await api(`/api/channels/${c.id}`, "PATCH", { record }); await refreshChannels(); }); } } }), "Record every stream"),
			button("Remove", "danger", async () => {
				if (await ask(`Remove ${c.title}?`, say("Its recordings stay."), [["Remove", "yes", "danger"]])) act(async () => { await api(`/api/channels/${c.id}`, "DELETE"); await refreshChannels(); });
			}))));
	}

	async function find(e) {
		e.preventDefault();
		const url = $("#urlInput").value.trim(), box = $("#resolveInfo");
		box.textContent = "Looking…";
		try {
			const i = await api(`/api/resolve?url=${encodeURIComponent(url)}`);
			box.replaceChildren(el("div", { class: "channel" }, picture(i.thumbnail_url, "avatar"), el("span", { class: "title" }, i.title), button("Add", "", () => act(async () => {
				await api("/api/channels", "POST", { url, title: i.title, channel_id: i.channel_id, thumbnail_url: i.thumbnail_url || null });
				box.textContent = ""; $("#urlInput").value = "";
				await refreshChannels();
			}))));
		} catch (err) { box.textContent = `Channel not found: ${err.message}`; }
	}

	/** Redraw only when something changed, so a button never moves from under a finger. */
	const seen = {};
	function changed(key, value) {
		const s = JSON.stringify(value);
		if (seen[key] === s) return false;
		seen[key] = s;
		return true;
	}
	async function refreshNow() {
		state.now = (await api("/api/now")).now;
		if (changed("now", [state.now, Math.floor(Date.now() / 60000)])) renderNow();
	}
	async function refreshLibrary() {
		const L = await api("/api/library");
		state.library = L;
		if (changed("library", { ...L, free: Math.round((L.free || 0) / 1e9) })) renderLibrary();
	}
	async function refreshChannels() { state.channels = await api("/api/channels"); renderChannels(); }

	function every(ms, fn) {
		const run = async () => {
			if (!document.hidden) {
				try { await fn(); $("#offline").hidden = true; } catch (e) { $("#offline").textContent = `YT-FOMO is not answering: ${e.message}`; $("#offline").hidden = false; }
			}
			setTimeout(run, ms);
		};
		run();
	}

	$("#addForm").addEventListener("submit", find);
	$("#spareOpen").addEventListener("click", chooseSpare);
	$("#search").addEventListener("input", (e) => { state.search = e.target.value; renderLibrary(); });
	refreshChannels().catch(() => {});
	every(4000, refreshNow);
	every(15000, refreshLibrary);
	api("/api/cleanup").then((c) => c.running && followCleanup()).catch(() => {});
})();
