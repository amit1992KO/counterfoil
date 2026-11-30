// Explicit work inspection is browser-local. Only named check/review actions write.
import { workSelectionEvent } from "/workstream_state.js";
export function createWorkReview({ api, openMethod }) {
	const $ = (id) => document.getElementById(id);
	const list = (value) => (Array.isArray(value) ? value : []);
	const text = (value) =>
		value === null || value === undefined
			? "Unknown"
			: typeof value === "object"
				? JSON.stringify(value, null, 2)
				: String(value);
	const node = (tag, value, className = "") => {
		const el = document.createElement(tag);
		el.className = className;
		if (value !== undefined) el.textContent = text(value);
		return el;
	};
	const button = (label, callback, className = "text-button") => {
		const el = node("button", label, className);
		el.type = "button";
		el.addEventListener("click", callback);
		return el;
	};
	const date = (value) =>
		value ? new Date(value).toLocaleString() : "Date unknown";
	const query = (fields) => new URLSearchParams(fields).toString();
	const wsNames = [
		"Grounding",
		"Work & acceptance",
		"Inquiry",
		"Change",
		"Continuity",
		"Learning",
	];
	const families = [
		"accounting",
		"capabilities",
		"open_questions",
		"comparisons",
		"dependencies",
		"learning",
	];
	const s = {
		index: null,
		ref: null,
		detail: null,
		receipt: null,
		receiptId: null,
		busy: false,
		loading: false,
		generation: 0,
		staleRead: false,
		key: null,
		nodes: [],
		limit: 40,
		selectedNode: null,
		review: null,
	};

	function notice(message = "", error = false) {
		$("work-notice").hidden = !message;
		$("work-notice").className = `notice ${error ? "error" : "coverage"}`;
		$("work-notice").textContent = message;
	}
	function meta(container, pairs) {
		const dl = node("dl", undefined, "review-meta");
		for (const [label, value] of pairs)
			dl.append(node("dt", label), node("dd", value));
		container.append(dl);
	}
	function raw(container, title, value) {
		const details = node("details", undefined, "review-raw");
		details.append(node("summary", title));
		const content = text(value);
		details.append(
			node(
				"pre",
				content.length > 60000
					? `${content.slice(0, 60000)}\n[Display shortened at 60,000 characters; source pin remains exact.]`
					: content,
			),
		);
		container.append(details);
	}
	function badge(value) {
		const label = text(value);
		const kind = /error|rejected/i.test(label)
			? "bad"
			: /unknown|question|partial|stale|gap|not |unreviewed/i.test(label)
				? "warning"
				: "";
		return node("span", label, `status ${kind}`);
	}
	function post(path, body) {
		return api(path, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify(body),
		});
	}
	function pins() {
		return list((s.receipt?.snapshot || s.detail?.snapshot)?.source_versions);
	}
	function sourceTitle(pin) {
		return pin.path || `${pin.kind}:${pin.id}`;
	}
	function samePin(a, b) {
		return (
			!!a &&
			!!b &&
			["kind", "provider", "path", "id", "revision", "sha256", "bytes"].every(
				(key) => a[key] === b[key],
			)
		);
	}
	function renderIndex() {
		if (!s.index) return;
		const term = $("work-search").value.trim().toLowerCase();
		const rows = list(s.index.works).filter((row) =>
			text(row).toLowerCase().includes(term),
		);
		$("work-count").textContent =
			`${rows.length} of ${s.index.works.length} work records (limit ${s.index.limit})` +
			(list(s.index.coverage?.omitted).length
				? ` · Partial coverage: ${s.index.coverage.omitted.length} unsupported or unavailable inputs omitted`
				: "");
		const box = $("work-list");
		box.replaceChildren();
		for (const row of rows) {
			const el = button("", () => openWork(row.work_ref), "work-choice");
			el.setAttribute("aria-pressed", String(s.ref === row.work_ref));
			el.append(
				node("strong", row.title || row.work_ref),
				node("span", row.work_ref),
				node("small", `Lane: ${row.lane || "Unassigned"}`),
			);
			box.append(el);
		}
		if (!rows.length)
			box.append(
				node(
					"p",
					s.index.works.length
						? "No work matches this search."
						: "No owner work records found. Use the project's existing work owner to create or register work.",
					"empty-state",
				),
			);
		const a = s.index.assignment || {};
		$("launch-assignment").textContent =
			`Next provider launch: ${a.work_ref || "Unassigned work"}. Lane: ${a.lane_ref || "Unassigned"}. Worker: ${a.worker_ref || "Unassigned"}. Change this explicitly with counterfoil work select or counterfoil work clear in the terminal.`;
	}
	async function refresh() {
		if (s.loading || s.busy) return;
		s.loading = true;
		const generation = s.generation;
		try {
			const index = await api("/api/works");
			if (generation !== s.generation) return;
			if (JSON.stringify(s.index) !== JSON.stringify(index)) {
				s.index = index;
				renderIndex();
			}
			if (s.ref) await loadDetail(generation);
			if (generation !== s.generation) return;
			if (s.staleRead && s.detail)
				notice(
					"Current work reloaded. Saved assessments retain their own capture dates and source pins.",
				);
			s.staleRead = false;
			setControls();
		} catch (error) {
			if (generation !== s.generation) return;
			s.staleRead = true;
			notice(
				`${error.message} Previously shown work may be out of date. Refresh before any action.`,
				true,
			);
			setControls();
		} finally {
			s.loading = false;
		}
	}
	async function loadDetail(generation, selectLatest = false) {
		const ref = s.ref;
		const detail = await api(`/api/work?${query({ work_ref: ref })}`);
		if (generation !== s.generation) return;
		const receiptId = selectLatest
			? detail.history[0]?.id || null
			: s.receiptId;
		let receipt = s.receipt;
		if (receiptId)
			receipt = await api(
				`/api/assessment?${query({ work_ref: ref, assessment_id: receiptId })}`,
			);
		if (generation !== s.generation) return;
		s.detail = detail;
		s.receiptId = receiptId;
		s.receipt = receipt;
		renderDetail();
		$("work-detail").hidden = false;
	}
	async function openWork(ref) {
		if (s.busy) return;
		const generation = ++s.generation;
		s.ref = ref;
		const selection = workSelectionEvent(ref, generation);
		document.dispatchEvent(
			new CustomEvent(selection.type, { detail: selection.detail }),
		);
		s.detail = null;
		s.receipt = null;
		s.receiptId = null;
		s.key = null;
		s.selectedNode = null;
		$("assessment-input").value = "";
		s.limit = 40;
		s.staleRead = true;
		$("work-detail").hidden = true;
		$("work-empty").hidden = true;
		$("handoff-result").hidden = true;
		$("work-node-detail").hidden = true;
		renderIndex();
		notice("Reading current work and saved assessment history…");
		try {
			await loadDetail(generation, true);
			if (generation !== s.generation) return;
			s.staleRead = false;
			notice(
				s.detail.writable
					? ""
					: "Read-only preview. Check without saving; recording assessments or reviews requires explicit project-bound adoption through the terminal.",
			);
			$("work-detail").hidden = false;
			$("work-title").focus({ preventScroll: true });
		} catch (error) {
			if (generation === s.generation) notice(error.message, true);
		}
		setControls();
	}
	function setControls() {
		const disabled = s.busy || s.staleRead || !s.detail;
		$("check-work").disabled = disabled;
		$("assessment-input").disabled = disabled;
		$("assessment-history").disabled = disabled;
		$("preview-handoff").disabled = disabled;
		$("open-review").disabled =
			disabled ||
			!s.detail?.writable ||
			!s.receipt?.persisted ||
			!!s.receipt?.review ||
			!!s.receipt?.stale;
		for (const el of $("work-list").querySelectorAll("button"))
			el.disabled = s.busy;
	}
	function renderDetail() {
		if (!s.detail) return;
		const key = JSON.stringify([s.detail, s.receipt]);
		if (key === s.key) return;
		s.key = key;
		const snapshot = s.detail.snapshot;
		const work = snapshot.work;
		const heading = $("work-identity");
		heading.replaceChildren();
		const title = node("h2", work.title || s.ref);
		title.id = "work-title";
		title.tabIndex = -1;
		heading.append(title, node("code", s.ref, "work-reference"));
		meta(heading, [
			["Owner", work.owner],
			["Lane", work.lane || "Unassigned"],
			[
				"Worker assertion",
				work.body.worker || work.body.worker_ref || "Unassigned / not declared",
			],
			["Current method", `Revision ${snapshot.method_revision ?? "unknown"}`],
			["Method digest", snapshot.method_digest],
		]);
		const input = $("assessment-input"),
			previousInput = input.value;
		input.replaceChildren(new Option("Existing work owner assertions", ""));
		for (const value of s.detail.inputs)
			input.append(
				new Option(`${value.path} (${value.freshness})`, value.path),
			);
		if (
			previousInput &&
			![...input.options].some((el) => el.value === previousInput)
		)
			input.append(
				new Option(
					`${previousInput} (no longer listed; check will validate)`,
					previousInput,
				),
			);
		input.value = previousInput;
		inputProvenance();
		$("input-template-command").textContent =
			`Resume this exact session:\n${s.detail.input_template.resume_command}\n\nThen run inside its Counterfoil shell:\n${s.detail.input_template.shell_command}`;
		$("check-work").textContent = s.detail.writable
			? "Check current work"
			: "Check without saving";
		const history = $("assessment-history");
		history.replaceChildren(new Option("Current sources (not assessed)", ""));
		if (s.receipt && !s.receipt.persisted)
			history.options[0].textContent = "Unsaved preview";
		for (const item of s.detail.history)
			history.append(
				new Option(
					`${date(item.created_at)} — ${item.review?.verdict || "Unreviewed"}${item.stale ? " (stale)" : ""} — ${item.id}`,
					item.id,
				),
			);
		history.value = s.receiptId || "";
		renderAssessment();
		renderDimensions();
		renderNodes();
		setControls();
		const limits = $("work-limits");
		limits.replaceChildren();
		for (const value of s.receipt?.limits || snapshot.limits)
			limits.append(node("li", value));
		if (s.selectedNode) showNode(s.selectedNode, false);
	}
	function inputProvenance() {
		const path = $("assessment-input").value;
		$("input-provenance").textContent = path
			? `${path}: assessment-input owner assertions. Selection does not apply it. Check validates project, work, method and all base source pins; a stale descriptor is refused.`
			: "Work owner assertions. Missing typed checks remain questions; owner documents are not automatically converted into semantic evidence.";
	}
	function renderAssessment() {
		const box = $("assessment-summary");
		box.replaceChildren();
		const r = s.receipt;
		if (!r)
			box.append(
				node(
					"p",
					"No assessment selected. Current source pins are visible below; invoke Check current work to evaluate them.",
					"empty-state",
				),
			);
		else {
			box.append(
				badge(
					r.stale
						? "Stale assessment / review cannot be reused"
						: r.review?.verdict || "Unreviewed assessment",
				),
			);
			meta(box, [
				["Assessment", r.id],
				["Captured", date(r.created_at)],
				[
					"Storage",
					r.persisted
						? "Saved append-only receipt"
						: "Unsaved read-only preview",
				],
				["Assessed method", `Revision ${r.method_revision ?? "unknown"}`],
				["Exact digest", r.digest],
				["Applied input", r.snapshot.input_file || "Work owner fields"],
				["Input provenance", r.snapshot.checks_provenance],
			]);
			for (const reason of list(r.stale_reasons))
				box.append(node("p", reason, "gap-row"));
			const current = new Map(
				list(s.detail.snapshot.source_versions).map((p) => [
					`${p.kind}:${p.path || p.id}`,
					p,
				]),
			);
			const changed = pins().filter((p) => {
				const now = current.get(`${p.kind}:${p.path || p.id}`);
				// Descriptor-only pins are checked by the engine's freshness test.
				return now && !samePin(p, now);
			});
			for (const pin of changed) {
				box.append(node("p", `Changed source: ${sourceTitle(pin)}`, "gap-row"));
				raw(box, "Assessed and current source versions", {
					assessed: pin,
					current: current.get(`${pin.kind}:${pin.path || pin.id}`),
				});
			}
			if (r.review) {
				meta(box, [
					["Reviewer", r.review.reviewer],
					["Reviewed", date(r.review.created_at)],
					["Rationale", r.review.rationale],
				]);
				raw(box, "Exact review receipt and named limits", r.review);
			}
		}
		const states = $("work-states");
		states.replaceChildren();
		for (const [key, title] of [
			["execution", "Execution"],
			["capture", "Capture coverage"],
			["remote_verification", "Dated remote receipt"],
			["artifact_acceptance", "Artifact acceptance"],
		]) {
			const cell = node("section");
			const value = r?.states?.[key];
			cell.append(node("h3", title), badge(value?.status || "Not assessed"));
			if (value) raw(cell, "Evidence and provenance", value);
			if (key === "remote_verification")
				cell.append(node("p", "No fresh remote check is performed here."));
			if (key === "capture")
				raw(
					cell,
					"Bounded capture coverage",
					(r?.snapshot || s.detail.snapshot).coverage,
				);
			states.append(cell);
		}
	}
	function renderDimensions() {
		const box = $("work-dimensions");
		const expanded = new Set(
			[...box.querySelectorAll("details[open]")].map((el) => el.dataset.ws),
		);
		box.replaceChildren();
		const capture = s.receipt?.snapshot || s.detail.snapshot;
		for (let i = 0; i < 6; i++) {
			const id = `WS0${i}`;
			const assessed = list(s.receipt?.workstreams).find((ws) => ws.id === id);
			const findings = list(s.receipt?.findings).filter((f) => f.ws === id);
			const row = node("details", undefined, "dimension-row");
			row.dataset.ws = id;
			row.open = expanded.has(id);
			const summary = node("summary");
			summary.append(
				node("strong", `${id} ${wsNames[i]}`),
				badge(assessed?.status || "Not assessed"),
				node("span", `${findings.length} findings`, "source-meta"),
			);
			const labels = node("span", undefined, "dimension-summary");
			for (const [label, value] of [
				["Declared", "Owner assertions"],
				["Observed", "Partial / unknown"],
				["Assessed", assessed ? `${findings.length} findings` : "Not checked"],
				[
					"Reviewed",
					s.receipt?.review
						? `${s.receipt.review.verdict}${s.receipt.stale ? " (stale)" : ""}`
						: "Unreviewed",
				],
			]) {
				const part = node("span");
				part.append(node("b", label), node("span", value));
				labels.append(part);
			}
			summary.append(labels);
			row.append(summary);
			const columns = node("div", undefined, "dimension-facts");
			const declared = node("section");
			declared.append(node("h3", "Declared"));
			const declarations =
				i === 2 || i === 4
					? capture.work.body[families[i]]
					: capture.checks?.[families[i]];
			declared.append(
				node(
					"p",
					declarations
						? `Owner supplied ${families[i].replaceAll("_", " ")} assertions.`
						: `No structured ${families[i].replaceAll("_", " ")} assertions supplied.`,
				),
			);
			raw(declared, "Method and owner check input", {
				method: capture.method?.[id] || "No method clause available",
				declarations: declarations ?? null,
				provenance:
					i === 2 || i === 4
						? "work owner assertions"
						: capture.checks_provenance,
			});
			const observed = node("section");
			observed.append(node("h3", "Observed"));
			const events = list(capture.events).filter(
				(e) => list(e.ws).includes(id) || e.ws === id,
			);
			const nodes = list(capture.graph?.nodes).filter((n) => n.ws === id);
			observed.append(
				node(
					"p",
					`${events.length} explicitly linked public events; ${nodes.length} source / work nodes. Capture remains partial or unknown.`,
				),
			);
			raw(observed, "Linked captured evidence", { events, nodes });
			if (s.receipt?.distinctions?.observed)
				raw(
					observed,
					"Assessment observation distinctions (whole work)",
					s.receipt.distinctions.observed,
				);
			const assessment = node("section");
			assessment.append(node("h3", "Assessed"));
			assessment.append(
				node(
					"p",
					assessed?.status ||
						"Run an explicit check to evaluate current evidence.",
				),
			);
			for (const finding of findings)
				assessment.append(
					button(
						finding.message,
						() => showNode({ kind: "finding", value: finding }),
						"dimension-finding",
					),
				);
			const reviewed = node("section");
			reviewed.append(node("h3", "Reviewed"));
			reviewed.append(
				node(
					"p",
					s.receipt?.review
						? `${s.receipt.review.verdict}${s.receipt.stale ? " (stale)" : ""}. This is a whole-assessment decision by ${s.receipt.review.reviewer}, not separate WS certification.`
						: "No explicit assessment review recorded.",
				),
			);
			columns.append(declared, observed, assessment, reviewed);
			row.append(columns);
			box.append(row);
		}
	}
	function renderNodes() {
		const capture = s.receipt?.snapshot || s.detail?.snapshot;
		if (!capture) return;
		const nodes = [
			...list(capture.graph?.nodes)
				.filter(
					(value) => value.kind === "work" || value.id === capture.work_ref,
				)
				.map((value) => ({ kind: "work", label: value.id, value })),
			...list(s.receipt?.findings).map((value) => ({
				kind: "finding",
				label: `${value.ws}: ${value.message}`,
				value,
			})),
			...list(capture.events).map((value) => ({
				kind: "event",
				label: value.label || value.kind || value.id,
				value,
			})),
			...list(capture.graph?.edges).map((value) => ({
				kind: "link",
				label: `${value.source} → ${value.target}`,
				value,
			})),
			...list(capture.source_versions).map((value) => ({
				kind: "pin",
				label: sourceTitle(value),
				value,
			})),
		];
		const term = $("work-evidence-search").value.trim().toLowerCase();
		const kind = $("work-evidence-kind").value;
		s.nodes = nodes.filter(
			(n) =>
				(!kind || kind === n.kind) &&
				(!term || text(n).toLowerCase().includes(term)),
		);
		const box = $("work-evidence-list");
		box.replaceChildren();
		for (const n of s.nodes.slice(0, s.limit)) {
			const el = button("", () => showNode(n), "evidence-row");
			const title = node("span");
			title.append(
				node("span", n.label, "evidence-title"),
				node(
					"span",
					n.kind === "event"
						? `${date(n.value.time)}; ${n.value.source_ref || text(n.value.source || "Source unknown")}`
						: n.kind === "finding"
							? `Correction owner: ${n.value.owner}`
							: n.kind === "link"
								? n.value.relation
								: n.kind === "work"
									? `Owner graph work; revision ${n.value.revision ?? "unknown"}`
									: `SHA-256: ${n.value.sha256 || "Unavailable"}`,
					"evidence-subtitle",
				),
			);
			el.append(title, badge(n.value.severity || n.kind));
			box.append(el);
		}
		if (!s.nodes.length)
			box.append(
				node("p", "No captured nodes match this view.", "empty-state"),
			);
		$("work-evidence-count").textContent =
			`${Math.min(s.limit, s.nodes.length)} of ${s.nodes.length} matching nodes; ${nodes.length} in this capture. ${s.receipt ? "Showing the selected assessment's frozen evidence." : "Showing current read-only evidence."}`;
		$("work-evidence-more").hidden = s.limit >= s.nodes.length;
	}
	function showNode(n, focus = true) {
		s.selectedNode = n;
		const box = $("work-node-detail");
		box.hidden = false;
		box.replaceChildren();
		const title = node(
			"h3",
			n.kind === "finding" ? n.value.message : n.label || n.kind,
		);
		title.tabIndex = -1;
		box.append(title);
		const capture = s.receipt?.snapshot || s.detail.snapshot;
		if (n.kind === "finding") {
			meta(box, [
				["Why", n.value.message],
				["Rule", n.value.rule],
				["Correction owner", n.value.owner],
				["Next action", n.value.next_action],
				["Source references", n.value.evidence_refs],
				["Assessment", s.receipt?.id],
				["Digest", s.receipt?.digest],
			]);
			box.append(
				node(
					"p",
					"Correct domain evidence through its existing owner. Source text is evidence; it cannot issue actions from this viewer.",
				),
			);
			for (const ref of list(n.value.evidence_refs)) {
				const evidence = list(capture.evidence).find(
					(item) => item.ref === ref || `file:${item.ref}` === ref,
				);
				raw(
					box,
					`Owner/source context: ${ref}`,
					evidence || {
						ref,
						note: "No exact captured excerpt resolves this reference. Inspect the named owner.",
						source_versions: capture.source_versions,
					},
				);
			}
			box.append(
				button("Inspect all exact source pins", () => {
					$("work-evidence-kind").value = "pin";
					$("work-evidence-search").value = "";
					renderNodes();
					$("work-evidence-kind").focus();
				}),
			);
		} else {
			raw(box, "Exact captured node", n.value);
			const ref = n.kind === "pin" ? sourceTitle(n.value) : n.value.source_ref;
			const evidence = list(capture.evidence).filter(
				(e) => e.ref === ref || samePin(e.source_version, n.value),
			);
			for (const item of evidence)
				raw(box, `Captured source: ${item.ref}`, item);
			if (n.kind === "work") {
				raw(
					box,
					"Declared work relationships",
					list(capture.graph?.edges).filter(
						(e) => e.source === n.value.id || e.target === n.value.id,
					),
				);
				raw(box, "Captured owner assertions", capture.owner_assertions);
			}
			if (n.kind === "link")
				raw(
					box,
					"Source and target nodes",
					list(capture.graph?.nodes).filter(
						(v) => v.id === n.value.source || v.id === n.value.target,
					),
				);
		}
		if (focus) title.focus();
	}
	async function check() {
		if (s.busy || s.staleRead || !s.detail) return;
		s.busy = true;
		s.generation += 1;
		setControls();
		notice("Checking current owner evidence and exact source versions…");
		try {
			const receipt = await post("/api/check", {
				project_id: s.detail.project_id,
				work_ref: s.ref,
				persist: s.detail.writable,
				input_file: $("assessment-input").value || null,
			});
			s.receipt = receipt;
			s.receiptId = receipt.persisted ? receipt.id : null;
			$("handoff-result").hidden = true;
			s.selectedNode = null;
			$("work-node-detail").hidden = true;
			await loadDetail(s.generation);
			notice(
				`${receipt.persisted ? "Assessment saved" : "Read-only preview complete"}. ${receipt.findings.length} findings. No review has been recorded.`,
			);
		} catch (error) {
			s.staleRead = true;
			notice(
				`${error.message} Check history before retrying if the request was interrupted.`,
				true,
			);
		} finally {
			s.busy = false;
			setControls();
		}
	}
	function openReview() {
		if ($("open-review").disabled) return;
		s.review = {
			project_id: s.receipt.project_id,
			work_ref: s.ref,
			assessment_id: s.receipt.id,
			expected_digest: s.receipt.digest,
		};
		$("review-form").reset();
		$("review-result").hidden = true;
		$("review-binding").textContent =
			`${s.receipt.id}. Captured ${date(s.receipt.created_at)}. Digest ${s.receipt.digest}.`;
		const gaps = $("review-gaps");
		gaps.replaceChildren();
		for (const f of s.receipt.findings)
			gaps.append(
				node(
					"p",
					`${f.severity}: ${f.message} Owner: ${f.owner}. Next: ${f.next_action}`,
					"gap-row",
				),
			);
		const limits = node("ul");
		for (const value of s.receipt.limits) limits.append(node("li", value));
		gaps.append(limits);
		// Verdict eligibility belongs to the shared review service. Its rejection
		// is displayed by saveReview while preserving the reviewer and rationale.
		$("review-dialog").showModal();
	}
	async function saveReview(event) {
		event.preventDefault();
		if (!s.review || s.busy || !$("review-form").reportValidity()) return;
		s.busy = true;
		s.generation += 1;
		setControls();
		$("save-review").disabled = true;
		$("close-review").disabled = true;
		const box = $("review-result");
		box.hidden = false;
		box.textContent = "Recording this exact assessment decision…";
		try {
			await post("/api/review", {
				...s.review,
				verdict: $("review-verdict").value,
				reviewer: $("reviewer-name").value.trim(),
				rationale: $("review-rationale").value.trim(),
			});
			$("review-dialog").close();
			await loadDetail(s.generation);
			notice(
				"Explicit review recorded. Its rationale, unresolved findings and limits remain attached.",
			);
		} catch (error) {
			box.textContent = `${error.message} Your rationale is preserved. Reload work to check current review state before retrying.`;
		} finally {
			s.busy = false;
			$("save-review").disabled = false;
			$("close-review").disabled = false;
			setControls();
		}
	}
	async function preview(event) {
		event.preventDefault();
		if (
			s.busy ||
			s.staleRead ||
			!s.detail ||
			!$("handoff-form").reportValidity()
		)
			return;
		s.busy = true;
		s.generation += 1;
		setControls();
		const box = $("handoff-result");
		box.hidden = false;
		box.replaceChildren(
			node("p", "Calculating the complete reviewed envelope…"),
		);
		try {
			const value = await post("/api/handoff/preview", {
				project_id: s.detail.project_id,
				work_ref: s.ref,
				budget: Number($("handoff-budget").value),
			});
			box.replaceChildren(
				badge(
					value.ready ? "Ready to pack from the terminal" : "Handoff not ready",
				),
			);
			meta(box, [
				["Budget", value.budget],
				[
					"Required bytes",
					value.required_bytes ?? value.bytes ?? "Unavailable",
				],
				["Envelope bytes", value.bytes ?? "Not packed"],
				["Reason", value.reason || "All mandatory envelope material fits."],
			]);
			if (value.packet) {
				raw(box, "Explicit omissions", value.packet.omissions);
				raw(box, "Bound review and limits", {
					review: value.packet.review,
					limits: value.packet.limits,
				});
				box.append(
					node(
						"p",
						"No handoff file has been written. Use counterfoil handoff pack --work with an explicit new --output path in the project terminal.",
					),
				);
			}
		} catch (error) {
			box.replaceChildren(node("p", error.message, "gap-row"));
		} finally {
			s.busy = false;
			setControls();
		}
	}
	$("work-search").addEventListener("input", renderIndex);
	$("assessment-input").addEventListener("change", inputProvenance);
	$("assessment-history").addEventListener("change", async () => {
		if (s.busy) return;
		s.receiptId = $("assessment-history").value || null;
		if (!s.receiptId) s.receipt = null;
		s.selectedNode = null;
		$("work-node-detail").hidden = true;
		s.busy = true;
		s.generation += 1;
		setControls();
		try {
			await loadDetail(s.generation);
		} catch (error) {
			s.staleRead = true;
			notice(error.message, true);
		} finally {
			s.busy = false;
			setControls();
		}
	});
	for (const id of ["work-evidence-search", "work-evidence-kind"])
		$(id).addEventListener(id.endsWith("search") ? "input" : "change", () => {
			s.limit = 40;
			renderNodes();
		});
	$("work-evidence-more").addEventListener("click", () => {
		s.limit += 40;
		renderNodes();
	});
	$("check-work").addEventListener("click", check);
	$("open-review").addEventListener("click", openReview);
	$("work-method").addEventListener("click", openMethod);
	$("review-form").addEventListener("submit", saveReview);
	$("close-review").addEventListener("click", () => $("review-dialog").close());
	$("review-dialog").addEventListener("cancel", (event) => {
		if (s.busy) event.preventDefault();
	});
	$("handoff-form").addEventListener("submit", preview);
	return { refresh };
}
