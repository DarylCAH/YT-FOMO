(function () {
	const $ = (s) => document.querySelector(s);
	const state = { library: null, now: [], channels: [], channel: "", search: "", selecting: false, selected: new Set(), first: new Set() };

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
	function ask(title, body, answers, dismiss = answers.length ? "Cancel" : "Close") {
		const d = $("#ask");
		$("#askTitle").textContent = title;
		$("#askBody").replaceChildren(...[body].flat());
		return new Promise((done) => {
			let picked = null;
			const cancel = button(dismiss, "secondary", () => d.close());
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
		return el("article", { class: `rec-card ${state.selecting && state.selected.has(r.path) ? "is-picked" : ""}` },
			state.selecting && el("label", { class: "tick" }, el("input", { type: "checkbox", "aria-label": `Select ${r.title}`, checked: state.selected.has(r.path), on: { change: (e) => {
				state.selected[e.target.checked ? "add" : "delete"](r.path);
				e.target.closest(".rec-card").classList.toggle("is-picked", e.target.checked);
				renderSelection();
			} } })),
			el("a", { class: "shot", href: fileUrl(r.path), "aria-label": `Play ${r.title}` }, picture(r.thumb), r.duration >= 60 && el("span", { class: "len" }, length(r.duration))),
			el("div", { class: "body" }, who(r), el("h3", { title: r.title }, r.title),
				el("div", { class: "mono muted small" }, `${day(r)} · ${bytes(r.size)}${r.take ? " · earlier copy" : ""}`),
				el("div", { class: "meta" }, chip(text, cls, ago(r.checked_at))),
				!state.selecting && el("div", { class: "row" },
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
		state.selected = new Set(chosen().map((r) => r.path));
		if (state.selecting) shown.sort((a, b) => state.first.has(b.path) - state.first.has(a.path));
		$("#recordings").replaceChildren(...shown.map(card));
		$("#empty").hidden = shown.length > 0;
		$("#totals").textContent = `${shown.length} · ${bytes(shown.reduce((a, r) => a + r.size, 0))}${L.free ? ` · ${bytes(L.free)} free` : ""}`;

		const names = [...new Set(L.recordings.map((r) => r.channel))].sort();
		if (state.channel && !names.includes(state.channel)) state.channel = "";
		$("#channelFilter").replaceChildren(...["", ...names].map((n) => el("button", { type: "button", class: "pill", "aria-pressed": String(state.channel === n), on: { click: () => { state.channel = n; renderLibrary(); } } }, n || "All")));

		$("#spareSection").hidden = !L.spare.count;
		$("#spareTitle").textContent = `Free up ${bytes(L.spare.size)}`;
		$("#spareText").textContent = `${L.spare.count} ${L.spare.count === 1 ? "recording is" : "recordings are"} public on YouTube.`;
		renderSelection();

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

	const chosen = () => state.library.recordings.filter((r) => state.selected.has(r.path));
	const weigh = (list) => bytes(list.reduce((a, r) => a + (r.size || 0), 0));
	const several = (n) => `${n} ${n === 1 ? "recording" : "recordings"}`;

	function renderSelection() {
		const list = chosen();
		$("#selectOpen").hidden = state.selecting || !state.library.recordings.length;
		$("#selectBar").hidden = !state.selecting;
		document.body.classList.toggle("selecting", state.selecting);
		$("#selectCount").textContent = list.length ? `${list.length} selected · ${weigh(list)}` : "None selected";
		$("#selectPublic").hidden = !state.library.recordings.some((r) => r.availability === "public" && !state.selected.has(r.path));
		$("#selectDelete").disabled = !list.length;
	}
	function select(on, paths = []) {
		state.selecting = on;
		state.selected = new Set(paths);
		state.first = new Set(paths); // ticked for you: shown first, and staying put when unticked
		renderLibrary();
	}
	/** The banner: the suggested recordings, ticked on the page itself. */
	function review() {
		state.channel = state.search = $("#search").value = "";
		select(true, state.library.recordings.filter((r) => r.spare).map((r) => r.path));
		$("#recordingsSection").scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
	}

	const titles = (list) => el("ul", { class: "titles" }, list.map((r) => {
		const [text, cls] = r.why === "unknown" ? ["YouTube did not say", ""] : AVAILABILITY[r.why || r.availability] || [r.why === "failed" ? "Could not be deleted" : "Not found", "gone"];
		return el("li", {}, el("span", {}, r.title || r.path), el("span", { class: `mono small ${cls === "gone" ? "warn" : "muted"}` }, text));
	}));

	async function deleteSelected() {
		const list = chosen();
		// Those already known not to be public are named here, so confirming covers them. The rest can have changed since the last check.
		const settled = (r) => ["unlisted", "members", "private", "gone"].includes(r.availability);
		const check = el("input", { type: "checkbox", checked: true });
		const a = await ask(`Delete ${several(list.length)}?`, [
			say(weigh(list)), titles(list),
			...(list.every(settled) ? [] : [el("label", { class: "switch" }, check, "Check public status first")]),
		], [["Delete", "yes", "danger"]]);
		if (!a) return;
		const ask_youtube = (r) => check.checked && !settled(r);
		await clean(list.filter(ask_youtube), list.filter((r) => !ask_youtube(r)));
	}

	async function clean(check, force) {
		try { await api("/api/cleanup", "POST", { paths: check.map((r) => r.path), force: force.map((r) => r.path) }); }
		catch (e) { await ask("That did not work", say(e.message), []); return; }
		select(false);
		await followCleanup();
	}

	/** One window from the first check to the result. */
	async function followCleanup() {
		const d = $("#ask"), bar = el("progress", { "aria-labelledby": "askTitle" }), line = el("p", { class: "mono", role: "status" });
		const stay = (e) => e.preventDefault();
		const cancel = button("Cancel", "secondary", async () => { cancel.disabled = true; await api("/api/cleanup/cancel", "POST").catch(() => {}); });
		$("#askBody").replaceChildren(bar, line);
		$("#askButtons").replaceChildren(cancel);
		d.addEventListener("cancel", stay);
		let c;
		try {
			for (;;) {
				c = await api("/api/cleanup");
				if (!c.running) break;
				const checking = c.phase === "checking", total = checking ? c.to_check : c.to_delete, done = Math.min(checking ? c.results.length : c.deleted, total);
				$("#askTitle").textContent = checking ? "Checking public status of the streams" : "Deleting";
				bar.max = total || 1;
				bar.value = done;
				line.textContent = `${done} of ${total}`;
				cancel.hidden = !checking;
				if (!d.open) d.showModal();
				await new Promise((r) => setTimeout(r, 700));
			}
		} finally {
			d.removeEventListener("cancel", stay);
			if (d.open) { const closed = new Promise((r) => d.addEventListener("close", r, { once: true })); d.close(); await closed; }
		}
		await refreshLibrary();
		if (c.cancelled) { await ask("Cancelled", say("Nothing was deleted."), []); return; }
		const gone = c.results.filter((r) => r.deleted), kept = c.results.filter((r) => !r.deleted), again = kept.filter((r) => r.why !== "missing");
		const a = await ask(gone.length ? `${weigh(gone)} freed` : "Nothing deleted", [
			gone.length > 0 && say(`${several(gone.length)} deleted.`),
			...(kept.length ? [say(`${several(kept.length)} kept:`), titles(kept)] : []),
		].filter(Boolean), again.length ? [["Delete anyway", "yes", "danger"]] : [], "Done");
		if (a) await clean([], again);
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
	$("#spareOpen").addEventListener("click", review);
	$("#selectOpen").addEventListener("click", () => select(true));
	$("#selectCancel").addEventListener("click", () => select(false));
	$("#selectPublic").addEventListener("click", () => select(true, [...state.selected, ...state.library.recordings.filter((r) => r.availability === "public").map((r) => r.path)]));
	$("#selectDelete").addEventListener("click", deleteSelected);
	document.addEventListener("keydown", (e) => { if (e.key === "Escape" && state.selecting && !$("#ask").open) select(false); });
	$("#search").addEventListener("input", (e) => { state.search = e.target.value; renderLibrary(); });
	refreshChannels().catch(() => {});
	every(4000, refreshNow);
	every(15000, refreshLibrary);
	api("/api/cleanup").then((c) => c.running && followCleanup()).catch(() => {});
})();
