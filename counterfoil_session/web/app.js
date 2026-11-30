// A browser-native view over the observer. Source text is always rendered as text.
// Nothing here can read arbitrary local files or control a running worker.
import { createWorkReview } from "/review.js";
import {
	acceptPage,
	failPage,
	graphEdges,
	initialWorkstreamState,
	pageRequest,
	safeText,
	scopeCoverageLabel,
	scopeEmptyMessage,
	selectProject,
	selectWork,
} from "/workstream_state.js";

(() => {
	const WS_IDS = ["WS00", "WS01", "WS02", "WS03", "WS04", "WS05"];
	const EVENT_PAGE_SIZE = 40;
	const $ = (id) => document.getElementById(id);
	const list = (value) => (Array.isArray(value) ? value : []);
	const string = (value) => {
		if (value === null || value === undefined) return "";
		if (typeof value === "object") return JSON.stringify(value, null, 2);
		return String(value);
	};
	const cleanLabel = (value) => string(value).replaceAll("_", " ");
	const make = (tag, className, value) => {
		const element = document.createElement(tag);
		if (className) element.className = className;
		if (value !== undefined) element.textContent = string(value);
		return element;
	};
	const state = {
		snapshot: null,
		token: "",
		view: "overview",
		selection: null,
		scope: null,
		graphExpanded: false,
		eventLimit: EVENT_PAGE_SIZE,
		loading: false,
		lastSuccess: 0,
		lastFailure: "",
		renderKeys: new Map(),
		graphNodes: new Map(),
		graphLinks: [],
		editor: null,
		scoped: initialWorkstreamState(),
		scopeInitialized: false,
		scopeRequest: 0,
		reviewGeneration: 0,
	};

	const workReview = createWorkReview({ api, openMethod });

	function date(value) {
		if (value === null || value === undefined || value === "") return null;
		const numeric = typeof value === "number" ? value : null;
		const parsed = new Date(
			numeric !== null && numeric < 1e12 ? numeric * 1000 : value,
		);
		return Number.isNaN(parsed.getTime()) ? null : parsed;
	}

	function dateLabel(value, full = false) {
		const parsed = date(value);
		if (!parsed) return string(value) || "Time unavailable";
		return parsed.toLocaleString(
			undefined,
			full
				? { dateStyle: "medium", timeStyle: "medium" }
				: {
						hour: "2-digit",
						minute: "2-digit",
						second: "2-digit",
						hour12: false,
					},
		);
	}

	function age(value) {
		const parsed = date(value);
		if (!parsed) return "unknown";
		const seconds = Math.floor((Date.now() - parsed.getTime()) / 1000);
		if (seconds < -5) return "ahead of this device clock";
		if (seconds < 5) return "just now";
		if (seconds < 60) return `${seconds}s ago`;
		if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
		if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
		return `${Math.floor(seconds / 86400)}d ago`;
	}

	function statusClass(value) {
		const text = string(value).toLowerCase();
		if (/(fail|error|rejected|crash|denied|invalid)/.test(text)) return "bad";
		if (
			/(block|missing|partial|pending|unknown|stale|interrupt|gap|unavailable|incomplete|unverified|unaccepted|unsuccessful|unlinked|not[ _-]?(observed|accepted|verified|complete|passed|recorded))/.test(
				text,
			)
		)
			return "warning";
		if (
			/(^|[ _-])(completed?|success(?:ful)?|passed?|verified|accepted)([ _-]|$)/.test(
				text,
			)
		)
			return "good";
		return "neutral";
	}

	function status(value, fallback = "Status not recorded") {
		return make(
			"span",
			`status ${statusClass(value)}`,
			cleanLabel(value) || fallback,
		);
	}

	function isFailure(event) {
		return (
			statusClass(event.status) === "bad" ||
			/(^|[_. -])(error|failure|failed)([_. -]|$)/i.test(string(event.kind))
		);
	}

	function changed(key, value) {
		const serialized = JSON.stringify(value);
		if (state.renderKeys.get(key) === serialized) return false;
		state.renderKeys.set(key, serialized);
		return true;
	}

	function legacyWorkstreams() {
		const observed = list(state.snapshot?.workstreams);
		return WS_IDS.map(
			(id) =>
				observed.find((ws) => ws.id === id) || {
					id,
					name: id,
					summary: "This capture did not return a workstream projection.",
					items: [],
					gaps: ["No workstream evidence was supplied by the observer."],
				},
		);
	}

	function workstreams() {
		const observed = list(state.scoped.workstreams);
		return WS_IDS.map(
			(id) =>
				observed.find((ws) => ws.id === id) || {
					id,
					name: id,
					summary: "No scoped page has been captured yet.",
					items: [],
					coverage: null,
				},
		);
	}

	function renderScope() {
		const scoped = state.scoped;
		$("scope-label").textContent = scoped.scopeLabel;
		$("scope-reference").textContent = scoped.workRef || "";
		$("scope-status").textContent = scoped.error
			? scoped.error
			: scoped.loading
				? "Reading an exact scoped page…"
				: scoped.captureId
					? `Capture ${scoped.captureId.slice(0, 12)} · ${scoped.nextCursor ? "More evidence is available from the server." : "No next page in the captured set."}`
					: "No scoped page has been captured. Select a saved work or explicit project context.";
		$("saved-work-scope").disabled = !state.snapshot?.session?.work_ref;
		$("saved-work-scope").setAttribute(
			"aria-pressed",
			String(
				scoped.scope === "work" &&
					scoped.workRef === state.snapshot?.session?.work_ref,
			),
		);
		$("project-scope").setAttribute(
			"aria-pressed",
			String(scoped.scope === "project"),
		);
		const shared = $("shared-context");
		const edges = $("scoped-edges");
		edges.replaceChildren();
		const proven = scoped.workRef
			? graphEdges(
					scoped.workstreams.flatMap((ws) => list(ws.items)),
					scoped.workRef,
				)
			: [];
		for (const edge of proven)
			edges.append(
				make(
					"p",
					"context-entry scoped-edge",
					`${safeText(edge.from)} → ${safeText(edge.to)} · ${cleanLabel(edge.relation)} · ${cleanLabel(edge.ownership)}`,
				),
			);
		if (!proven.length)
			edges.append(
				make(
					"p",
					"",
					scoped.error
						? "Scoped relationships are unavailable."
						: "No explicit owner relationship captured.",
				),
			);
		shared.replaceChildren();
		for (const item of list(scoped.sharedContext))
			shared.append(
				make(
					"p",
					"context-entry",
					`${safeText(item.label || item.id)} · ${safeText(item.owner_ref)}`,
				),
			);
		if (!scoped.sharedContext.length)
			shared.append(
				make(
					"p",
					"",
					scoped.error
						? "Shared context is unavailable."
						: "No shared context captured in this page.",
				),
			);
		const unknown = $("unattributed-context");
		unknown.replaceChildren();
		for (const item of list(scoped.unattributed))
			unknown.append(
				make(
					"p",
					"context-entry",
					`${safeText(item.status || "unattributed")} · ${safeText(item.provider || item.owner_ref || "source unknown")}`,
				),
			);
		if (!scoped.unattributed.length)
			unknown.append(
				make(
					"p",
					"",
					scoped.error
						? "Unattributed inputs are unavailable."
						: "No unattributed inputs reported in this page.",
				),
			);
		$("more-workstream-items").hidden =
			!scoped.nextCursor || scoped.loading || !!scoped.error;
	}

	async function loadScopedPage(reset = false) {
		if (!state.snapshot?.session?.project_id || state.scoped.scope === "none")
			return;
		if (reset) {
			state.scoped =
				state.scoped.scope === "work"
					? selectWork(state.scoped, state.scoped.workRef)
					: selectProject(state.scoped);
		}
		const generation = state.scoped.generation;
		const cursor = state.scoped.nextCursor;
		const request = ++state.scopeRequest;
		const query = pageRequest(
			state.scoped,
			state.snapshot.session.project_id,
			state.snapshot.session.replica_id,
		);
		state.scoped = { ...state.scoped, loading: true, error: "" };
		renderScope();
		try {
			const page = await api(`/api/workstreams?${query}`);
			if (
				request !== state.scopeRequest ||
				generation !== state.scoped.generation
			)
				return;
			state.scoped = acceptPage(state.scoped, page, generation, cursor);
			state.renderKeys.clear();
			renderScope();
			renderNavigation();
			renderWorkstream();
		} catch (error) {
			if (
				request !== state.scopeRequest ||
				generation !== state.scoped.generation
			)
				return;
			state.scoped = failPage(state.scoped, error, generation, cursor);
			state.renderKeys.clear();
			renderScope();
			renderNavigation();
			renderWorkstream();
		}
	}

	function entityId(value) {
		if (value && typeof value === "object")
			return string(value.id || value.name || value.path);
		return string(value);
	}

	function inheritedIdentity(value) {
		return /^inherited:/i.test(entityId(value));
	}

	function eventWs(event) {
		return list(event.ws)
			.map(entityId)
			.filter((id) => WS_IDS.includes(id));
	}

	function sourceLabel(source) {
		if (!source) return "Source location not supplied";
		if (typeof source === "string") return source;
		const path = string(source.path);
		return path
			? `${path}${source.line ? `:${source.line}` : ""}`
			: "Source location not supplied";
	}

	function laneName(id) {
		const lane = list(state.snapshot?.lanes).find(
			(item) => entityId(item.id) === id,
		);
		return string(lane?.name) || id;
	}

	function empty(container, title, description) {
		const box = make("div", "empty-state");
		box.append(make("strong", "", title), make("span", "", description));
		container.append(box);
	}

	function parseToken(input) {
		let value = input.trim();
		if (value.includes("#")) value = value.slice(value.indexOf("#") + 1);
		if (value.startsWith("token="))
			return new URLSearchParams(value).get("token") || "";
		try {
			return decodeURIComponent(value);
		} catch {
			return value;
		}
	}

	function storeToken(token) {
		state.token = token;
		try {
			sessionStorage.setItem("counterfoil-session-token", token);
		} catch {
			/* Memory-only token still works. */
		}
	}

	function initializeToken() {
		const fragment = window.location.hash.slice(1);
		if (fragment) {
			storeToken(parseToken(fragment));
			// Do not retain credentials in browser history or subsequent copied URLs.
			window.history.replaceState(
				null,
				"",
				window.location.pathname + window.location.search,
			);
		} else {
			try {
				state.token = sessionStorage.getItem("counterfoil-session-token") || "";
			} catch {
				state.token = "";
			}
		}
	}

	function showAuth(message) {
		$("auth-panel").hidden = false;
		$("loading-panel").hidden = true;
		$("auth-explanation").textContent =
			message ||
			"Open the session URL printed by Counterfoil, or paste its token below. It stays in this browser tab.";
		$("connection-status").textContent = "Token required";
		$("connection-dot").className = "connection-dot waiting";
	}

	async function api(path, options = {}) {
		const controller = new AbortController();
		const timeout = window.setTimeout(() => controller.abort(), 15000);
		try {
			const response = await fetch(path, {
				...options,
				headers: { "X-Counterfoil-Token": state.token, ...options.headers },
				cache: "no-store",
				credentials: "same-origin",
				signal: controller.signal,
			});
			let body;
			try {
				body = await response.json();
			} catch {
				throw new Error(
					`The local server returned an unreadable response (${response.status}).`,
				);
			}
			if (!response.ok) {
				const error = new Error(
					string(body?.error) || `Request failed (${response.status}).`,
				);
				error.status = response.status;
				throw error;
			}
			return body;
		} finally {
			window.clearTimeout(timeout);
		}
	}

	async function refresh() {
		if (state.loading) return;
		if (!state.token) {
			showAuth();
			return;
		}
		state.loading = true;
		$("refresh-button").disabled = true;
		try {
			const snapshot = await api("/api/state");
			if (
				!snapshot ||
				typeof snapshot !== "object" ||
				!snapshot.session ||
				!Array.isArray(snapshot.events)
			) {
				throw new Error(
					"The local server did not return a session evidence snapshot.",
				);
			}
			if (state.snapshot && state.snapshot.session.id !== snapshot.session.id) {
				state.editor = null;
				state.selection = null;
				state.scope = null;
				state.renderKeys.clear();
				state.scopeInitialized = false;
				state.scopeRequest += 1;
				state.scoped = initialWorkstreamState();
				$("method-dialog").close();
				$("event-filters").reset();
			}
			state.snapshot = snapshot;
			if (!state.scopeInitialized) {
				state.scopeInitialized = true;
				const chosen = snapshot.session.work_ref
					? selectWork(state.scoped, snapshot.session.work_ref)
					: {
							...initialWorkstreamState(),
							scope: "none",
							scopeLabel: "No selected work",
						};
				state.scoped =
					chosen === state.scoped
						? {
								...initialWorkstreamState(),
								scope: "none",
								scopeLabel: "Saved work reference is unsupported",
							}
						: chosen;
				if (state.scoped.scope === "work") loadScopedPage();
			}
			state.lastSuccess = Date.now();
			state.lastFailure = "";
			$("auth-panel").hidden = true;
			$("loading-panel").hidden = true;
			$("error-banner").hidden = true;
			$("session-content").hidden = false;
			render();
			if (state.view === "work") await workReview.refresh();
		} catch (error) {
			state.lastFailure =
				error.name === "AbortError"
					? "The local observer did not respond within 15 seconds."
					: error.message;
			if (error.status === 401 || error.status === 403) {
				showAuth(
					"The session token was rejected. Open the current session URL printed by Counterfoil or enter its token.",
				);
			}
			$("loading-panel").hidden = true;
			$("error-banner").hidden = false;
			$("error-banner").textContent =
				`${state.lastFailure} ${state.snapshot ? "The evidence below is the last successful capture and may be out of date." : "No evidence has been loaded. Check that the Counterfoil session server is still running, then refresh."}`;
			updateFreshness();
		} finally {
			state.loading = false;
			$("refresh-button").disabled = false;
		}
	}

	function updateFreshness() {
		if (!state.token) return;
		const seconds = state.lastSuccess
			? (Date.now() - state.lastSuccess) / 1000
			: Infinity;
		const mode =
			state.lastFailure || seconds > 30
				? "stale"
				: seconds > 15
					? "waiting"
					: "fresh";
		$("freshness-dot").className = `tiny-dot ${mode}`;
		$("connection-dot").className =
			`connection-dot ${mode === "fresh" ? "connected" : mode === "stale" ? "error" : "waiting"}`;
		$("connection-status").textContent =
			mode === "fresh"
				? "Connected"
				: state.lastFailure
					? "Capture unavailable"
					: "Awaiting refresh";
		$("freshness-label").textContent = state.lastSuccess
			? `Captured ${age(state.lastSuccess)}${mode === "stale" ? " · stale" : ""}`
			: "No successful capture";
		const timestamps = list(state.snapshot?.sources)
			.map((source) => date(source.mtime)?.getTime())
			.filter(Number.isFinite);
		$("source-freshness").textContent = timestamps.length
			? `Latest source update ${age(Math.max(...timestamps))}`
			: "Source update time unavailable";
	}

	function render() {
		const snapshot = state.snapshot;
		const session = snapshot.session;
		const project = string(session.project || snapshot.project);
		const projectName =
			project.split("/").filter(Boolean).pop() || "Local project";
		$("project-name").textContent = projectName;
		$("project-name").title = project;
		$("session-id").textContent =
			`Session ${string(session.id)} · Process revision ${session.method_revision ?? "unknown"}`;
		$("session-id").title = project;
		$("session-purpose").textContent = string(session.purpose) || project;
		$("revision-badge").textContent = `r${session.method_revision ?? "?"}`;
		const available = list(snapshot.sources).filter(
			(source) => source.exists,
		).length;
		$("capture-summary").textContent =
			`${available}/${list(snapshot.sources).length} sources available · ${list(snapshot.events).filter(isFailure).length} failure events`;
		const latestLaunch = list(snapshot.launches)
			.slice()
			.sort(
				(a, b) =>
					(date(b.started_at)?.getTime() || 0) -
					(date(a.started_at)?.getTime() || 0),
			)[0];
		$("launch-summary").textContent = latestLaunch
			? `Latest launch: ${latestLaunch.provider || "worker"} · r${latestLaunch.method_revision ?? "?"} · ${cleanLabel(latestLaunch.status) || "status unknown"}`
			: "No shell launches recorded";
		$("capture-time").textContent =
			`Observed ${dateLabel(snapshot.observed_at)}`;
		$("capture-time").title = dateLabel(snapshot.observed_at, true);
		updateFreshness();
		renderNavigation();
		renderScope();
		renderCoverage();
		renderGraph();
		renderWorkstream();
		renderSources();
		renderFilterOptions();
		renderTimeline();
		renderInspector();
		if (state.editor && state.editor.revision !== session.method_revision) {
			$("method-change-notice").hidden = false;
			$("method-change-notice").textContent =
				`Revision ${session.method_revision} is now available. This draft still starts from revision ${state.editor.revision}. Saving will check for conflicts; your edits have been preserved.`;
			$("reload-method").hidden = false;
		}
	}

	function renderNavigation() {
		const streams = workstreams();
		if (
			changed("navigation", [
				streams.map((ws) => [
					ws.id,
					ws.name,
					list(ws.items).length,
					ws.coverage,
				]),
				state.view,
				state.scoped.error,
				state.scoped.captureId,
			])
		) {
			const nav = $("ws-navigation");
			nav.replaceChildren();
			for (const ws of streams) {
				const button = make(
					"button",
					`nav-button ${state.view === ws.id ? "active" : ""} ${Object.keys(ws.coverage?.omitted_by_reason || {}).length ? "has-gap" : ""}`,
				);
				button.type = "button";
				button.title = `${ws.id} ${string(ws.name)}: ${scopeCoverageLabel(state.scoped, ws.coverage, list(ws.items).length)}`;
				if (state.view === ws.id) button.setAttribute("aria-current", "page");
				button.append(
					make("span", "ws-nav-code", ws.id),
					make("span", "ws-nav-name", ws.name || ws.id),
					make(
						"span",
						"ws-nav-count",
						scopeCoverageLabel(
							state.scoped,
							ws.coverage,
							list(ws.items).length,
						),
					),
				);
				button.addEventListener("click", () => showView(ws.id));
				nav.append(button);
			}
		}
		$("overview-nav").classList.toggle("active", state.view === "overview");
		$("sources-nav").classList.toggle("active", state.view === "sources");
		$("work-nav").classList.toggle("active", state.view === "work");
		for (const [id, active] of [
			["overview-nav", state.view === "overview"],
			["sources-nav", state.view === "sources"],
			["work-nav", state.view === "work"],
		]) {
			if (active) $(id).setAttribute("aria-current", "page");
			else $(id).removeAttribute("aria-current");
		}
	}

	function renderCoverage() {
		const streams = legacyWorkstreams();
		const stats = state.snapshot.stats || {};
		const captureProblems = [
			["malformed_lines", "malformed log lines skipped"],
			["partial_lines", "incomplete log lines skipped"],
			["oversize_lines", "oversized log lines skipped"],
			["events_omitted", "events omitted by capture limits"],
			["items_omitted", "evidence items omitted by capture limits"],
		].filter(([key]) => Number(stats[key]) > 0);
		const emptyStreams = streams.filter((ws) => !list(ws.items).length);
		const errors = list(state.snapshot.errors);
		const missingSources = list(state.snapshot.sources).filter(
			(source) => !source.exists,
		);
		const gaps = streams.flatMap((ws) =>
			list(ws.gaps).map((gap) => `${ws.id}: ${string(gap)}`),
		);
		if (
			!changed("coverage", [
				emptyStreams.map((ws) => ws.id),
				gaps,
				errors,
				missingSources,
				state.snapshot.limits,
				stats,
			])
		)
			return;
		const banner = $("coverage-banner");
		banner.replaceChildren();
		banner.hidden =
			!gaps.length &&
			!errors.length &&
			!missingSources.length &&
			!emptyStreams.length &&
			!captureProblems.length;
		if (!banner.hidden) {
			const parts = [];
			if (emptyStreams.length)
				parts.push(
					`${emptyStreams.length} of 6 workstreams have no captured evidence`,
				);
			if (gaps.length) parts.push(`${gaps.length} coverage gaps`);
			if (missingSources.length)
				parts.push(`${missingSources.length} unavailable sources`);
			if (errors.length) parts.push(`${errors.length} capture errors`);
			for (const [key, label] of captureProblems)
				parts.push(`${stats[key]} ${label}`);
			const details = make("details");
			details.append(
				make("summary", "", `Project observer · ${parts.join(" · ")}`),
			);
			const items = make("ul");
			for (const [key, label] of captureProblems)
				items.append(make("li", "", `${stats[key]} ${label}.`));
			for (const gap of gaps.slice(0, 30)) items.append(make("li", "", gap));
			if (gaps.length > 30)
				items.append(
					make(
						"li",
						"",
						`${gaps.length - 30} more gaps are available in the workstream views.`,
					),
				);
			for (const source of missingSources)
				items.append(make("li", "", `Unavailable: ${sourceLabel(source)}`));
			for (const error of errors) items.append(make("li", "", error));
			if (emptyStreams.length && !gaps.length)
				items.append(
					make(
						"li",
						"",
						`No evidence for ${emptyStreams.map((ws) => ws.id).join(", ")}. Absence of captured evidence does not establish absence of work.`,
					),
				);
			details.append(items);
			banner.append(details);
		}
		const limits = $("capture-limits");
		limits.replaceChildren();
		for (const limit of list(state.snapshot.limits))
			limits.append(make("li", "", limit));
		if (!list(state.snapshot.limits).length)
			limits.append(
				make(
					"li",
					"",
					"The observer supplied no additional capture-limit descriptions. Coverage is bounded by the sources and events shown here.",
				),
			);
		const errorBox = $("observer-errors");
		errorBox.replaceChildren();
		for (const error of errors)
			errorBox.append(make("p", "capture-error", error));
		const counts = $("capture-stats");
		counts.replaceChildren();
		const statLabels = {
			malformed_lines: "Malformed lines skipped",
			partial_lines: "Incomplete lines skipped",
			oversize_lines: "Oversized lines skipped",
			hidden_blocks_omitted: "Hidden blocks excluded",
			events_omitted: "Events omitted by capture limits",
			items_omitted: "Evidence items omitted by capture limits",
			linked_workers: "Linked worker logs",
		};
		for (const [key, value] of Object.entries(stats)) {
			counts.append(
				make("dt", "", statLabels[key] || cleanLabel(key)),
				make("dd", "", value),
			);
		}
		if (!Object.keys(stats).length)
			counts.append(
				make("dt", "", "Capture counts not supplied"),
				make("dd", "", "Unknown"),
			);
	}

	function showView(view) {
		state.view = view;
		state.scope = WS_IDS.includes(view)
			? { type: "workstream", id: view }
			: null;
		state.selection = null;
		state.eventLimit = EVENT_PAGE_SIZE;
		$("map-view").hidden = view !== "overview";
		$("workstream-view").hidden = !WS_IDS.includes(view);
		$("sources-view").hidden = view !== "sources";
		$("work-review-view").hidden = view !== "work";
		$("timeline-section").hidden =
			view === "sources" || view === "work" || WS_IDS.includes(view);
		document.querySelector(".observation-label").textContent =
			view === "work" ? "Explicit checks & reviews" : "Read-only observation";
		$("page-title").textContent =
			view === "overview"
				? "Session map"
				: view === "sources"
					? "Sources & changes"
					: view === "work"
						? "Work & review"
						: `${view} ${workstreams().find((ws) => ws.id === view)?.name || ""}`;
		render();
		if (view === "work") workReview.refresh();
		$("main").focus({ preventScroll: true });
	}

	function graphModel() {
		const events = list(state.snapshot.events);
		const laneMap = new Map(
			list(state.snapshot.lanes).map((lane) => [
				entityId(lane.id),
				{ ...lane, eventCount: 0 },
			]),
		);
		const workers = new Map();
		const links = new Map();
		function addLink(from, to, kind = "event") {
			const key = `${from}\u0000${to}\u0000${kind}`;
			const existing = links.get(key);
			if (existing) existing.count += 1;
			else links.set(key, { from, to, kind, count: 1 });
		}
		for (const event of events) {
			const laneId = entityId(event.lane);
			const workerId = entityId(event.worker);
			if (laneId && !laneMap.has(laneId))
				laneMap.set(laneId, {
					id: laneId,
					name: laneId,
					status: "Event reference",
					eventCount: 0,
				});
			if (laneId) laneMap.get(laneId).eventCount += 1;
			if (workerId) {
				if (!workers.has(workerId))
					workers.set(workerId, {
						id: workerId,
						eventCount: 0,
						lanes: new Set(),
						failures: 0,
					});
				const worker = workers.get(workerId);
				worker.eventCount += 1;
				if (laneId) worker.lanes.add(laneId);
				if (isFailure(event)) worker.failures += 1;
				if (laneId) addLink(`lane:${laneId}`, `worker:${workerId}`);
				for (const ws of eventWs(event))
					addLink(`worker:${workerId}`, `workstream:${ws}`);
			} else if (laneId) {
				for (const ws of eventWs(event))
					addLink(`lane:${laneId}`, `workstream:${ws}`);
			}
		}
		for (const ws of legacyWorkstreams()) {
			for (const item of list(ws.items)) {
				const laneId = entityId(item.lane);
				if (laneId) {
					if (!laneMap.has(laneId))
						laneMap.set(laneId, {
							id: laneId,
							name: laneId,
							status: "Record reference",
							eventCount: 0,
						});
					addLink(`lane:${laneId}`, `workstream:${ws.id}`, "record");
				}
			}
		}
		return {
			lanes: [...laneMap.values()],
			workers: [...workers.values()],
			links: [...links.values()],
		};
	}

	function renderGraph() {
		if (state.view !== "overview") return;
		const model = graphModel();
		if (
			!changed("graph", [
				model.lanes,
				model.workers,
				model.links,
				legacyWorkstreams(),
				state.graphExpanded,
				state.selection?.type,
				state.selection?.id,
			])
		)
			return;
		const laneLimit = state.graphExpanded ? model.lanes.length : 12;
		const workerLimit = state.graphExpanded ? model.workers.length : 10;
		const lanes = model.lanes.slice(0, laneLimit);
		const workers = model.workers.slice(0, workerLimit);
		const laneBox = $("graph-lanes");
		const workerBox = $("graph-workers");
		const wsBox = $("graph-workstreams");
		laneBox.replaceChildren();
		workerBox.replaceChildren();
		wsBox.replaceChildren();
		state.graphNodes.clear();
		state.graphLinks = model.links;
		$("lane-count").textContent = `${model.lanes.length} observed`;
		const inheritedCount = model.workers.filter((worker) =>
			inheritedIdentity(worker.id),
		).length;
		$("worker-count").textContent =
			`${model.workers.length - inheritedCount} observed${inheritedCount ? ` + ${inheritedCount} unlinked` : ""}`;
		$("expand-graph").hidden =
			model.lanes.length <= 12 && model.workers.length <= 10;
		$("expand-graph").textContent = state.graphExpanded
			? "Condense graph"
			: "Show all nodes";
		for (const lane of lanes) {
			const node = graphNode("lane", lane, lane.name || lane.id);
			const meta = make("span", "graph-node-meta");
			meta.append(
				status(lane.status),
				make("span", "", `${lane.eventCount} events`),
			);
			node.append(meta);
			laneBox.append(node);
		}
		for (const worker of workers) {
			const node = graphNode("worker", worker, worker.id);
			if (inheritedIdentity(worker.id)) node.classList.add("record-identity");
			const meta = make(
				"span",
				"graph-node-meta",
				`${worker.eventCount} events`,
			);
			if (worker.failures) meta.append(status(`${worker.failures} failures`));
			if (inheritedIdentity(worker.id))
				meta.append(status("Unlinked record identity"));
			node.append(meta);
			workerBox.append(node);
		}
		for (const ws of legacyWorkstreams()) {
			const node = graphNode("workstream", ws, ws.name || ws.id);
			node.classList.add("ws-node");
			node.classList.toggle("has-evidence", !!list(ws.items).length);
			node
				.querySelector(".graph-node-name")
				.prepend(make("span", "ws-code", ws.id));
			const meta = make(
				"span",
				"graph-node-meta",
				`${list(ws.items).length} project-capped items`,
			);
			if (list(ws.gaps).length)
				meta.append(status(`${list(ws.gaps).length} gaps`));
			node.append(meta);
			wsBox.append(node);
		}
		if (!lanes.length)
			laneBox.append(
				make(
					"div",
					"graph-empty",
					"No lane identities captured. Lane relationships appear when records or events identify them.",
				),
			);
		if (!workers.length)
			workerBox.append(
				make(
					"div",
					"graph-empty",
					"No worker identities captured. Unattributed activity remains available in chronology.",
				),
			);
		const displayedLinks = model.links.filter(
			(link) =>
				state.graphNodes.has(link.from) && state.graphNodes.has(link.to),
		);
		const parts = [];
		if (
			lanes.length < model.lanes.length ||
			workers.length < model.workers.length
		)
			parts.push(
				`Showing ${lanes.length}/${model.lanes.length} lanes and ${workers.length}/${model.workers.length} workers.`,
			);
		parts.push(
			`${displayedLinks.length} visible project-context relationships. Legacy totals unknown.`,
		);
		$("graph-scope").textContent = parts.join(" ");
		requestAnimationFrame(drawGraphEdges);
	}

	function graphNode(type, entity, title) {
		const id = entityId(entity.id);
		const key = `${type}:${id}`;
		const selected =
			state.selection?.type === type && state.selection?.id === id;
		const node = make("button", `graph-node${selected ? " selected" : ""}`);
		node.type = "button";
		node.setAttribute("aria-pressed", String(selected));
		node.title = `${title}. Inspect ${type} evidence.`;
		node.append(make("span", "graph-node-name", title));
		node.addEventListener("click", () => select(type, entity, true));
		state.graphNodes.set(key, node);
		return node;
	}

	function drawGraphEdges() {
		if (state.view !== "overview") return;
		const canvas = $("process-graph");
		const svg = $("graph-edges");
		const bounds = canvas.getBoundingClientRect();
		if (!bounds.width) return;
		svg.replaceChildren();
		svg.setAttribute("viewBox", `0 0 ${bounds.width} ${bounds.height}`);
		const selectedKey = state.selection
			? `${state.selection.type}:${state.selection.id}`
			: "";
		for (const link of state.graphLinks) {
			const from = state.graphNodes.get(link.from);
			const to = state.graphNodes.get(link.to);
			if (!from || !to) continue;
			const a = from.getBoundingClientRect();
			const b = to.getBoundingClientRect();
			const x1 = a.right - bounds.left;
			const y1 = a.top + a.height / 2 - bounds.top;
			const x2 = b.left - bounds.left;
			const y2 = b.top + b.height / 2 - bounds.top;
			const middle = (x1 + x2) / 2;
			const path = document.createElementNS(
				"http://www.w3.org/2000/svg",
				"path",
			);
			path.setAttribute(
				"d",
				`M ${x1} ${y1} C ${middle} ${y1}, ${middle} ${y2}, ${x2} ${y2}`,
			);
			const highlighted =
				selectedKey && (link.from === selectedKey || link.to === selectedKey);
			path.setAttribute(
				"class",
				`graph-edge${link.kind === "record" ? " record-edge" : ""}${highlighted ? " highlighted" : selectedKey ? " dimmed" : ""}`,
			);
			svg.append(path);
		}
	}

	function renderWorkstream() {
		if (!WS_IDS.includes(state.view)) return;
		const ws = workstreams().find((item) => item.id === state.view);
		if (
			!changed("workstream", [
				ws,
				state.selection?.type,
				state.selection?.id,
				state.scoped.error,
				state.scoped.captureId,
			])
		)
			return;
		$("workstream-title").textContent = ws.name || ws.id;
		$("workstream-summary").textContent = state.scoped.error
			? "Scoped page unavailable."
			: string(ws.summary);
		$("workstream-count").textContent = scopeCoverageLabel(
			state.scoped,
			ws.coverage,
			list(ws.items).length,
		);
		const gaps = $("workstream-gaps");
		gaps.replaceChildren();
		for (const [reason, amount] of Object.entries(
			ws.coverage?.omitted_by_reason || {},
		))
			gaps.append(
				make("p", "gap-row", `${amount} omitted · ${cleanLabel(reason)}`),
			);
		if (ws.coverage && !ws.coverage.total_known)
			gaps.append(
				make("p", "gap-row", "Total unknown; this capture is partial."),
			);
		const items = $("workstream-items");
		items.replaceChildren();
		for (const [index, item] of list(ws.items).entries()) {
			const entity = {
				...item,
				id: item.id || `${ws.id}-item-${index}`,
				workstream: ws.id,
			};
			const button = evidenceRow(
				entity.label || entity.id,
				`${entity.owner_ref || "Owner unknown"} · ${cleanLabel(entity.ownership || "unknown")} · ${cleanLabel(entity.relation || "unattributed")}`,
				entity.ownership,
			);
			button.classList.toggle(
				"selected",
				state.selection?.type === "item" &&
					state.selection.id === entityId(entity.id),
			);
			button.addEventListener("click", () => select("item", entity));
			items.append(button);
		}
		if (!list(ws.items).length)
			empty(
				items,
				state.scoped.error
					? "Scoped evidence unavailable"
					: state.scoped.captureId
						? "No scoped evidence captured"
						: "Awaiting scoped page",
				scopeEmptyMessage(state.scoped, ws.coverage),
			);
		$("more-workstream-items").hidden =
			!state.scoped.nextCursor || state.scoped.loading || !!state.scoped.error;
	}

	function evidenceRow(title, subtitle, stateValue) {
		const button = make("button", "evidence-row");
		button.type = "button";
		const text = make("span");
		text.append(make("span", "evidence-title", title));
		if (subtitle) text.append(make("span", "evidence-subtitle", subtitle));
		button.append(text);
		if (stateValue) button.append(status(stateValue));
		return button;
	}

	function renderSources() {
		if (state.view !== "sources") return;
		const snapshot = state.snapshot;
		if (
			!changed("sources", [
				snapshot.sources,
				snapshot.source_changes,
				snapshot.launches,
			])
		)
			return;
		const sourceBox = $("source-list");
		sourceBox.replaceChildren();
		for (const source of list(snapshot.sources)) {
			const row = make("div", "source-row");
			const heading = make("div", "source-row-top");
			heading.append(
				make("strong", "", source.provider || "Project source"),
				status(source.exists ? "Available" : "Unavailable"),
			);
			row.append(heading, make("code", "source-path", source.path));
			const bytes = Number.isFinite(source.bytes)
				? `${source.bytes.toLocaleString()} bytes`
				: "Size unavailable";
			row.append(
				make(
					"p",
					"source-meta",
					`${bytes} · Modified ${dateLabel(source.mtime, true)}`,
				),
			);
			sourceBox.append(row);
		}
		if (!list(snapshot.sources).length)
			empty(
				sourceBox,
				"No input sources reported",
				"Connect explicit source paths through the Counterfoil session shell to observe provider activity.",
			);
		const changes = $("source-changes");
		changes.replaceChildren();
		for (const [index, change] of list(snapshot.source_changes).entries()) {
			const button = evidenceRow(
				change.path || "Source version change",
				`Observed ${dateLabel(change.observed_at, true)}`,
				"Changed",
			);
			button.addEventListener("click", () =>
				select("change", {
					...change,
					id: change.id || `${change.path}-${index}`,
				}),
			);
			changes.append(button);
		}
		if (!list(snapshot.source_changes).length)
			empty(
				changes,
				"No source changes recorded",
				"Version comparisons begin as sources are captured. This is not a full project file-change audit.",
			);
		const launches = $("launch-list");
		launches.replaceChildren();
		for (const launch of list(snapshot.launches)) {
			const button = evidenceRow(
				`${launch.provider || "Worker"} · ${launch.id}`,
				`Started ${dateLabel(launch.started_at, true)} · Process revision ${launch.method_revision ?? "not recorded"}`,
				launch.status,
			);
			button.addEventListener("click", () => select("launch", launch));
			launches.append(button);
		}
		if (!list(snapshot.launches).length)
			empty(
				launches,
				"No launches recorded by this shell",
				"Observed provider logs can predate this session. They do not establish a launch through this shell.",
			);
	}

	function renderFilterOptions() {
		const events = list(state.snapshot.events);
		const lanes = [
			...new Set(events.map((event) => entityId(event.lane)).filter(Boolean)),
		].sort();
		const kinds = [
			...new Set(events.map((event) => string(event.kind)).filter(Boolean)),
		].sort();
		for (const [id, values, heading] of [
			["lane-filter", lanes, "All lanes"],
			["kind-filter", kinds, "All event kinds"],
		]) {
			if (!changed(id, values)) continue;
			const selectBox = $(id);
			const previous = selectBox.value;
			selectBox.replaceChildren();
			const initial = make("option", "", heading);
			initial.value = "";
			selectBox.append(initial);
			for (const value of values) {
				const option = make(
					"option",
					"",
					id === "lane-filter" ? laneName(value) : cleanLabel(value),
				);
				option.value = value;
				selectBox.append(option);
			}
			if (previous && !values.includes(previous)) {
				const option = make("option", "", `${previous} (outside capture)`);
				option.value = previous;
				selectBox.append(option);
			}
			selectBox.value = previous;
		}
	}

	function scopedEvents(scope = state.scope) {
		return list(state.snapshot.events).filter((event) => {
			if (!scope) return true;
			if (scope.type === "lane") return entityId(event.lane) === scope.id;
			if (scope.type === "worker") return entityId(event.worker) === scope.id;
			if (scope.type === "workstream") return eventWs(event).includes(scope.id);
			return true;
		});
	}

	function renderTimeline() {
		if (state.view === "sources") return;
		const query = $("event-search").value.trim().toLowerCase();
		const lane = $("lane-filter").value;
		const kind = $("kind-filter").value;
		const failures = $("failure-filter").checked;
		const filtered = scopedEvents().filter((event) => {
			if (lane && entityId(event.lane) !== lane) return false;
			if (kind && string(event.kind) !== kind) return false;
			if (failures && !isFailure(event)) return false;
			return (
				!query ||
				[
					event.label,
					event.kind,
					event.detail,
					event.lane,
					event.worker,
					event.source,
					event.ws,
					event.status,
				]
					.map(string)
					.join(" ")
					.toLowerCase()
					.includes(query)
			);
		});
		filtered.sort(
			(a, b) => (date(b.time)?.getTime() || 0) - (date(a.time)?.getTime() || 0),
		);
		const visible = filtered.slice(0, state.eventLimit);
		$("event-count").textContent =
			`${visible.length} of ${filtered.length} matching · ${list(state.snapshot.events).length} captured`;
		$("timeline-subtitle").textContent =
			`Newest first. Times are shown in ${Intl.DateTimeFormat().resolvedOptions().timeZone || "your local time zone"}. Select an event for its source.`;
		$("more-events").hidden = visible.length >= filtered.length;
		$("more-events").textContent =
			`Load next ${Math.min(EVENT_PAGE_SIZE, filtered.length - visible.length)} events`;
		$("reset-filters").hidden = !query && !lane && !kind && !failures;
		const scope = $("active-scope");
		if (changed("active-scope", [state.scope, state.view])) {
			scope.replaceChildren();
			scope.hidden = !state.scope;
			if (state.scope) {
				scope.append(
					make(
						"span",
						"",
						`Showing events linked to ${state.scope.type === "lane" ? laneName(state.scope.id) : state.scope.id}.`,
					),
				);
				const clear = make("button", "", "Show all events");
				clear.type = "button";
				clear.addEventListener("click", () => {
					state.scope = null;
					renderTimeline();
				});
				scope.append(clear);
			}
		}
		if (
			!changed("timeline", [
				visible,
				query,
				lane,
				kind,
				failures,
				state.scope,
				state.selection?.type,
				state.selection?.id,
			])
		)
			return;
		const eventBox = $("event-list");
		eventBox.replaceChildren();
		for (const event of visible) {
			const selected =
				state.selection?.type === "event" &&
				state.selection.id === entityId(event.id);
			const row = make("button", `event-row${selected ? " selected" : ""}`);
			row.type = "button";
			row.setAttribute("aria-pressed", String(selected));
			row.title = `Inspect ${string(event.label) || cleanLabel(event.kind)}. ${sourceLabel(event.source)}`;
			const time = make("span", "event-time", dateLabel(event.time));
			const parsed = date(event.time);
			if (parsed)
				time.append(
					make(
						"small",
						"",
						parsed.toLocaleDateString(undefined, {
							month: "short",
							day: "numeric",
						}),
					),
				);
			const evidence = make("span");
			evidence.append(
				make(
					"span",
					"event-label",
					event.label || cleanLabel(event.kind) || "Observed event",
				),
			);
			const subline = make("span", "event-subline");
			subline.append(
				make(
					"span",
					"event-kind",
					cleanLabel(event.kind) || "Kind not recorded",
				),
			);
			for (const ws of eventWs(event))
				subline.append(make("span", "ws-tag", ws));
			evidence.append(subline);
			const identity = make(
				"span",
				"event-identity",
				event.lane ? laneName(entityId(event.lane)) : "Unassigned lane",
			);
			identity.append(
				make("small", "", entityId(event.worker) || "Worker not identified"),
			);
			row.append(time, evidence, identity, status(event.status));
			row.addEventListener("click", () => select("event", event));
			eventBox.append(row);
		}
		if (!visible.length)
			empty(
				eventBox,
				list(state.snapshot.events).length
					? "No events match this view"
					: "No events captured",
				list(state.snapshot.events).length
					? "Clear the search, filters, or selected scope to inspect other captured events."
					: "The observer has not returned exposed events from the configured sources. See capture sources and limits for available evidence.",
			);
	}

	function select(type, entity, filter = false) {
		state.selection = { type, id: entityId(entity.id), entity };
		if (filter) {
			state.scope = { type, id: entityId(entity.id) };
			state.eventLimit = EVENT_PAGE_SIZE;
		}
		renderGraph();
		renderWorkstream();
		renderTimeline();
		renderInspector();
		// Focus the inspector only on user selection, never on periodic refresh.
		$("inspector-title")?.focus({ preventScroll: true });
	}

	function resolveSelection() {
		if (!state.selection) return null;
		const { type, id, entity } = state.selection;
		if (type === "event")
			return (
				list(state.snapshot.events).find((item) => entityId(item.id) === id) ||
				entity
			);
		if (type === "lane")
			return (
				list(state.snapshot.lanes).find((item) => entityId(item.id) === id) ||
				entity
			);
		if (type === "workstream")
			return workstreams().find((item) => item.id === id) || entity;
		if (type === "launch")
			return (
				list(state.snapshot.launches).find(
					(item) => entityId(item.id) === id,
				) || entity
			);
		if (type === "item")
			return (
				list(
					workstreams().find((ws) => ws.id === entity.workstream)?.items,
				).find((item) => entityId(item.id) === id) || entity
			);
		return entity;
	}

	function addMeta(container, values) {
		const dl = make("dl", "inspector-meta");
		for (const [label, value] of values) {
			if (value === null || value === undefined || value === "") continue;
			dl.append(make("dt", "", label), make("dd", "", value));
		}
		if (dl.children.length) container.append(dl);
	}

	function inspectorSection(container, title) {
		const section = make("section", "inspector-section");
		section.append(make("h3", "", title));
		container.append(section);
		return section;
	}

	function addRaw(container, value) {
		const text = string(value);
		if (!text) {
			container.append(
				make("p", "inspector-empty", "No detail supplied in this capture."),
			);
			return;
		}
		container.append(
			make(
				"pre",
				"",
				text.length > 60000
					? `${text.slice(0, 60000)}\n\n[Display shortened after 60,000 characters.]`
					: text,
			),
		);
	}

	function addSource(container, source) {
		const section = inspectorSection(container, "Source location");
		section.append(make("code", "source-location", sourceLabel(source)));
		if (source?.path || typeof source === "string") {
			const copy = make("button", "text-button", "Copy source location");
			copy.type = "button";
			copy.addEventListener("click", async () => {
				try {
					await navigator.clipboard.writeText(sourceLabel(source));
					copy.textContent = "Copied";
				} catch {
					copy.textContent = "Select the path above to copy";
				}
			});
			section.append(copy);
		}
		section.append(
			make(
				"p",
				"source-note",
				"Location and excerpt come from the captured record. This viewer does not open arbitrary project files.",
			),
		);
		if (source?.excerpt) addRaw(section, source.excerpt);
	}

	function addRelatedEvents(container, scope) {
		const events = scopedEvents(scope)
			.slice()
			.sort(
				(a, b) =>
					(date(b.time)?.getTime() || 0) - (date(a.time)?.getTime() || 0),
			);
		const section = inspectorSection(
			container,
			`Linked chronology (${events.length})`,
		);
		for (const event of events.slice(0, 15)) {
			const button = make(
				"button",
				"inspector-event",
				event.label || cleanLabel(event.kind),
			);
			button.type = "button";
			button.append(
				make(
					"small",
					"",
					`${dateLabel(event.time)} · ${cleanLabel(event.status) || "Status not recorded"}`,
				),
			);
			button.addEventListener("click", () => select("event", event));
			section.append(button);
		}
		if (!events.length)
			section.append(
				make(
					"p",
					"inspector-empty",
					"No captured events carry this identity. Inspect record evidence and source references separately.",
				),
			);
		if (events.length > 15)
			section.append(
				make(
					"p",
					"source-note",
					`${events.length - 15} more linked events are available in the filtered chronology.`,
				),
			);
	}

	function renderInspector() {
		const selection = state.selection;
		$("inspector").hidden = !selection;
		document
			.querySelector(".shell")
			.classList.toggle("inspecting", !!selection);
		requestAnimationFrame(drawGraphEdges);
		if (!selection) {
			state.renderKeys.delete("inspector");
			return;
		}
		const entity = resolveSelection();
		const related = ["lane", "worker", "workstream"].includes(selection.type)
			? scopedEvents(selection)
			: [];
		if (!changed("inspector", [selection.type, entity, related])) return;
		const panel = $("inspector-content");
		panel.replaceChildren();
		const { type, id } = selection;
		panel.append(
			make(
				"span",
				"inspector-kicker",
				type === "item" ? "Workstream evidence" : cleanLabel(type),
			),
		);
		const title = make(
			"h2",
			"",
			entity.label ||
				entity.name ||
				entity.path ||
				entity.id ||
				"Captured evidence",
		);
		title.id = "inspector-title";
		title.tabIndex = -1;
		panel.append(title);
		if (entity.status) panel.append(status(entity.status));
		if (type === "item") {
			addMeta(panel, [
				["Owner reference", entity.owner_ref],
				["Ownership", entity.ownership],
				["Relation", entity.relation],
				["Workstream", entity.workstream],
			]);
			panel.append(
				make(
					"p",
					"inspector-description",
					entity.summary || "No summary supplied",
				),
			);
			addRaw(inspectorSection(panel, "Exact source pin"), entity.source_pin);
		} else if (type === "event") {
			addMeta(panel, [
				["Time", entity.time ? dateLabel(entity.time, true) : ""],
				["Kind", cleanLabel(entity.kind)],
				["Lane", laneName(entityId(entity.lane))],
				["Worker", entityId(entity.worker)],
				["Workstreams", eventWs(entity).join(", ") || entity.workstream],
				["Event ID", entity.id],
			]);
			if (
				type === "event" &&
				!list(state.snapshot.events).some((event) => entityId(event.id) === id)
			)
				panel.append(
					make(
						"p",
						"gap-row",
						"This selected event is outside the latest bounded capture. The detail below is retained from your previous selection.",
					),
				);
			addSource(panel, entity.source);
			addRaw(inspectorSection(panel, "Captured detail"), entity.detail);
		} else if (type === "lane") {
			if (entity.role)
				panel.append(make("p", "inspector-description", entity.role));
			addMeta(panel, [
				["Lane ID", entity.id],
				["Contract", cleanLabel(entity.contract_status)],
				["Worker", cleanLabel(entity.worker_status)],
				["Review", cleanLabel(entity.review_status)],
			]);
			const skills = inspectorSection(panel, "Declared skills");
			if (list(entity.skills).length) {
				const chips = make("div", "inspector-chips");
				for (const skill of list(entity.skills))
					chips.append(make("span", "inspector-chip", skill));
				skills.append(chips);
			} else
				skills.append(
					make(
						"p",
						"inspector-empty",
						"No skills declared in this lane's roster.",
					),
				);
			skills.append(
				make(
					"p",
					"source-note",
					"These are roster declarations. Observed skill execution appears as calls in chronology.",
				),
			);
			const refs = inspectorSection(panel, "Record references");
			for (const ref of list(entity.source_refs))
				refs.append(make("p", "source-location", sourceLabel(ref)));
			if (!list(entity.source_refs).length)
				refs.append(
					make("p", "inspector-empty", "No lane source references supplied."),
				);
			addRelatedEvents(panel, selection);
		} else if (type === "worker") {
			panel.append(
				make(
					"p",
					"inspector-description",
					inheritedIdentity(id)
						? "This inherited identity is recorded in source evidence; it is not a linked worker. The observer has not established a worker's own log for this identity."
						: "This identity appears on captured events. Event presence does not prove the worker is still running.",
				),
			);
			const laneIds = [
				...new Set(
					related.map((event) => entityId(event.lane)).filter(Boolean),
				),
			];
			addMeta(panel, [
				["Worker ID", id],
				["Lanes", laneIds.map(laneName).join(", ") || "Not attributed"],
				["Events", related.length],
				["Failures", related.filter(isFailure).length],
			]);
			addRelatedEvents(panel, selection);
		} else if (type === "workstream") {
			panel.append(make("p", "inspector-description", entity.summary));
			const gaps = inspectorSection(panel, "Coverage");
			for (const gap of list(entity.gaps))
				gaps.append(make("p", "gap-row", gap));
			if (!list(entity.gaps).length)
				gaps.append(
					make(
						"p",
						"inspector-empty",
						"No explicit gaps were reported for this workstream. This is not an acceptance determination.",
					),
				);
			const evidence = inspectorSection(
				panel,
				`Record evidence (${list(entity.items).length})`,
			);
			for (const [index, item] of list(entity.items).slice(0, 20).entries()) {
				const button = make("button", "inspector-event", item.label || item.id);
				button.type = "button";
				button.append(make("small", "", cleanLabel(item.status)));
				button.addEventListener("click", () =>
					select("item", {
						...item,
						id: item.id || `${entity.id}-item-${index}`,
						workstream: entity.id,
					}),
				);
				evidence.append(button);
			}
			if (!list(entity.items).length)
				evidence.append(
					make("p", "inspector-empty", "No evidence items captured."),
				);
			const open = make(
				"button",
				"text-button",
				`Open all ${entity.id} evidence`,
			);
			open.type = "button";
			open.addEventListener("click", () => showView(entity.id));
			evidence.append(open);
			addRelatedEvents(panel, selection);
		} else if (type === "change") {
			addMeta(panel, [["Observed", dateLabel(entity.observed_at, true)]]);
			addRaw(inspectorSection(panel, "Previous source version"), entity.before);
			addRaw(inspectorSection(panel, "Observed source version"), entity.after);
		} else if (type === "launch") {
			addMeta(panel, [
				["Provider", entity.provider],
				["Started", dateLabel(entity.started_at, true)],
				[
					"Ended",
					entity.ended_at ? dateLabel(entity.ended_at, true) : "Not recorded",
				],
				["Exit code", entity.exit_code],
				["Revision", entity.method_revision],
			]);
			addRaw(inspectorSection(panel, "Launch receipt"), entity);
		}
	}

	function openMethod() {
		if (!state.snapshot) return;
		if (!state.editor) loadMethod();
		$("method-dialog").showModal();
	}

	function loadMethod() {
		const session = state.snapshot.session;
		const method = session.method || {};
		state.editor = {
			revision: session.method_revision,
			original: { ...method },
			saving: false,
		};
		$("method-version").textContent =
			`${session.method_source === "project" ? "Project method" : "Session process"} · revision ${session.method_revision ?? "unknown"}`;
		$("save-method").textContent =
			session.method_source === "project"
				? "Save project draft"
				: "Save for next launch";
		document.querySelector(".method-explanation").textContent =
			session.method_source === "project"
				? "Prepare a change to this project's method. Saving creates a draft; the local apply command makes it active for later launches."
				: "Save a session revision for the next worker. Running workers and project instructions stay unchanged.";
		const fields = $("method-fields");
		fields.replaceChildren();
		for (const ws of workstreams()) {
			const field = make("div", "method-field");
			const label = make("label");
			label.htmlFor = `method-${ws.id}`;
			label.append(
				make("span", "", ws.id),
				document.createTextNode(string(ws.name || ws.id)),
			);
			const textarea = make("textarea");
			textarea.id = `method-${ws.id}`;
			textarea.name = ws.id;
			textarea.rows = 6;
			textarea.maxLength = 8000;
			textarea.required = true;
			textarea.value = string(method[ws.id]);
			textarea.addEventListener("input", renderImpact);
			field.append(label, textarea);
			fields.append(field);
		}
		$("revision-reason").value = "";
		$("method-change-notice").hidden = true;
		$("method-result").hidden = true;
		$("reload-method").hidden = true;
		renderImpact();
		renderRevisionHistory();
	}

	function draftMethod() {
		return Object.fromEntries(
			WS_IDS.map((id) => [id, $(`method-${id}`).value]),
		);
	}

	function renderImpact() {
		if (!state.editor) return;
		const draft = draftMethod();
		const changedWs = WS_IDS.filter(
			(id) => draft[id] !== string(state.editor.original[id]),
		);
		$("revision-impact").textContent = changedWs.length
			? `${changedWs.join(", ")} will change in the saved ${state.snapshot.session.method_source === "project" ? "project draft; apply it locally before launching with it" : "session revision"}. Current workers keep their launch snapshot.`
			: "No workstreams changed. Edit a workstream to prepare a new revision.";
		$("save-method").disabled =
			!changedWs.length ||
			state.editor.saving ||
			!Number.isInteger(state.editor.revision);
	}

	function renderRevisionHistory() {
		const box = $("revision-list");
		box.replaceChildren();
		for (const revision of list(state.snapshot.revisions).slice().reverse()) {
			const entry = make("div", "revision-entry");
			entry.append(
				make(
					"strong",
					"",
					`Revision ${revision.revision ?? revision.id ?? "unknown"}`,
				),
			);
			const time =
				revision.at ||
				revision.created_at ||
				revision.saved_at ||
				revision.time;
			if (time) entry.append(make("p", "", dateLabel(time, true)));
			entry.append(make("p", "", revision.reason || "Reason not recorded"));
			box.append(entry);
		}
		if (!list(state.snapshot.revisions).length)
			box.append(
				make(
					"p",
					"revision-entry",
					"No revision history was included in this capture.",
				),
			);
	}

	async function saveMethod(event) {
		event.preventDefault();
		if (
			!state.editor ||
			state.editor.saving ||
			!$("method-form").reportValidity()
		)
			return;
		const method = draftMethod();
		const reason = $("revision-reason").value.trim();
		if (!reason) {
			$("revision-reason").setCustomValidity(
				"Describe why this process should change.",
			);
			$("revision-reason").reportValidity();
			return;
		}
		const editor = state.editor;
		editor.saving = true;
		renderImpact();
		$("save-method").textContent = "Saving revision…";
		$("close-method").disabled = true;
		$("reload-method").disabled = true;
		const resultBox = $("method-result");
		resultBox.hidden = true;
		try {
			const saved = await api("/api/revision", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({
					expected_revision: editor.revision,
					method,
					reason,
				}),
			});
			if (!Number.isInteger(saved.revision) || !saved.method)
				throw new Error(
					"The server response did not confirm a saved revision. Refresh before retrying to check whether it was persisted.",
				);
			if (saved.draft) {
				resultBox.className = "success";
				resultBox.textContent = `Draft saved. Apply it from this project's terminal: ${saved.apply_command}. The project method and running workers are unchanged.`;
				await refresh();
				return;
			}
			editor.revision = saved.revision;
			editor.original = { ...saved.method };
			state.snapshot.session.method_revision = saved.revision;
			state.snapshot.session.method = { ...saved.method };
			$("method-version").textContent =
				`Session process · revision ${saved.revision}`;
			$("method-change-notice").hidden = true;
			$("reload-method").hidden = true;
			resultBox.className = "success";
			resultBox.textContent = `Revision ${saved.revision} saved. It applies to the next worker you start through this session. Running workers and project sources were not changed by this save.`;
			$("revision-reason").value = "";
			await refresh();
			renderRevisionHistory();
		} catch (error) {
			resultBox.className = "error";
			resultBox.textContent =
				error.status === 409
					? `Revision conflict. ${error.message} Your draft is preserved. Refresh the session, then replace this draft with the latest revision when you are ready; copy any edits you want to retain first.`
					: `${error.name === "AbortError" ? "The save request timed out; it may still have reached the server." : error.message} Your draft is preserved. Refresh to check the current revision before retrying.`;
			$("reload-method").hidden = false;
			await refresh();
		} finally {
			editor.saving = false;
			resultBox.hidden = false;
			$("save-method").textContent =
				state.snapshot.session.method_source === "project"
					? "Save project draft"
					: "Save for next launch";
			$("close-method").disabled = false;
			$("reload-method").disabled = false;
			renderImpact();
		}
	}

	$("auth-form").addEventListener("submit", (event) => {
		event.preventDefault();
		storeToken(parseToken($("session-token").value));
		$("session-token").value = "";
		refresh();
	});
	$("refresh-button").addEventListener("click", async () => {
		await refresh();
		if (state.snapshot && state.scoped.scope !== "none") loadScopedPage(true);
	});
	$("saved-work-scope").addEventListener("click", () => {
		const ref = state.snapshot?.session?.work_ref;
		if (!ref) return;
		const chosen = selectWork(state.scoped, ref);
		if (chosen === state.scoped) return;
		state.scopeRequest += 1;
		state.scoped = chosen;
		state.renderKeys.clear();
		render();
		loadScopedPage();
	});
	$("project-scope").addEventListener("click", () => {
		state.scopeRequest += 1;
		state.scoped = selectProject(state.scoped);
		state.renderKeys.clear();
		render();
		loadScopedPage();
	});
	document.addEventListener("counterfoil:work-selection", (event) => {
		const { workRef, generation } = event.detail || {};
		if (!Number.isInteger(generation) || generation <= state.reviewGeneration)
			return;
		const chosen = selectWork(state.scoped, workRef);
		if (chosen === state.scoped) return;
		state.reviewGeneration = generation;
		state.scopeRequest += 1;
		state.scoped = chosen;
		state.renderKeys.clear();
		render();
		loadScopedPage();
	});
	$("more-workstream-items").addEventListener("click", () => {
		if (state.scoped.nextCursor && !state.scoped.loading) loadScopedPage();
	});
	$("overview-nav").addEventListener(
		"click",
		() => state.snapshot && showView("overview"),
	);
	document.querySelector(".brand").addEventListener("click", (event) => {
		event.preventDefault();
		if (state.snapshot) showView("overview");
	});
	$("sources-nav").addEventListener(
		"click",
		() => state.snapshot && showView("sources"),
	);
	$("method-nav").addEventListener("click", openMethod);
	$("work-nav").addEventListener(
		"click",
		() => state.snapshot && showView("work"),
	);
	$("expand-graph").addEventListener("click", () => {
		state.graphExpanded = !state.graphExpanded;
		renderGraph();
	});
	$("close-inspector").addEventListener("click", () => {
		state.selection = null;
		renderInspector();
		renderGraph();
		renderWorkstream();
		renderTimeline();
	});
	$("event-filters").addEventListener("submit", (event) =>
		event.preventDefault(),
	);
	$("event-search").addEventListener("input", () => {
		state.eventLimit = EVENT_PAGE_SIZE;
		if (state.snapshot) renderTimeline();
	});
	for (const id of ["lane-filter", "kind-filter", "failure-filter"])
		$(id).addEventListener("change", () => {
			state.eventLimit = EVENT_PAGE_SIZE;
			renderTimeline();
		});
	$("reset-filters").addEventListener("click", () => {
		$("event-filters").reset();
		state.eventLimit = EVENT_PAGE_SIZE;
		renderTimeline();
	});
	$("more-events").addEventListener("click", () => {
		state.eventLimit += EVENT_PAGE_SIZE;
		renderTimeline();
	});
	$("method-form").addEventListener("submit", saveMethod);
	$("revision-reason").addEventListener("input", () =>
		$("revision-reason").setCustomValidity(""),
	);
	$("close-method").addEventListener("click", () => $("method-dialog").close());
	$("method-dialog").addEventListener("cancel", (event) => {
		if (state.editor?.saving) event.preventDefault();
	});
	$("reload-method").addEventListener("click", async () => {
		await refresh();
		if (!state.lastFailure) loadMethod();
	});
	document.addEventListener("keydown", (event) => {
		if (event.key === "Escape" && state.selection && !$("method-dialog").open)
			$("close-inspector").click();
	});
	window.addEventListener("resize", () =>
		requestAnimationFrame(drawGraphEdges),
	);
	if (typeof ResizeObserver !== "undefined")
		new ResizeObserver(drawGraphEdges).observe($("process-graph"));
	initializeToken();
	refresh();
	window.setInterval(refresh, 5000);
	window.setInterval(updateFreshness, 1000);
})();
