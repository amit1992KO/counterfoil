// Pure scoped-page state. The browser adapter owns fetch/abort and uses textContent.
export const WS_IDS = ["WS00", "WS01", "WS02", "WS03", "WS04", "WS05"];

export function safeText(value) {
	if (value === null || value === undefined) return "";
	return typeof value === "string" ? value : String(value);
}

export function initialWorkstreamState() {
	return {
		generation: 0,
		scope: "project",
		workRef: null,
		scopeLabel: "Project context · explicit compatibility view",
		workstreams: [],
		sharedContext: [],
		unattributed: [],
		nextCursor: null,
		captureId: null,
		loading: false,
		error: "",
	};
}

export function selectWork(state, workRef) {
	if (typeof workRef !== "string" || !/^(file|record):[^\s]+$/.test(workRef))
		return state;
	return {
		...initialWorkstreamState(),
		generation: state.generation + 1,
		scope: "work",
		workRef,
		scopeLabel: `Selected work · ${workRef}`,
	};
}

export function selectProject(state) {
	return { ...initialWorkstreamState(), generation: state.generation + 1 };
}

export function workSelectionEvent(workRef, generation) {
	return {
		type: "counterfoil:work-selection",
		detail: { workRef, generation },
	};
}

export function pageRequest(state, projectId, replicaId, limit = 60) {
	const fields = new URLSearchParams({
		project_id: projectId,
		scope: state.scope,
		limit: String(limit),
	});
	if (replicaId) fields.set("replica_id", replicaId);
	if (state.scope === "work" && state.workRef)
		fields.set("work_ref", state.workRef);
	if (state.nextCursor) fields.set("cursor", state.nextCursor);
	return fields;
}

export function acceptPage(state, page, generation, requestedCursor = null) {
	if (
		generation !== state.generation ||
		!page ||
		page.schema !== "counterfoil-workstream-page-v1" ||
		page.scope?.scope !== state.scope ||
		(page.scope?.work_ref || null) !== state.workRef ||
		requestedCursor !== state.nextCursor ||
		(requestedCursor && page.capture_id !== state.captureId)
	)
		return state;
	const before = new Map(state.workstreams.map((ws) => [ws.id, ws]));
	const streams = WS_IDS.map((id) => {
		const incoming = (page.workstreams || []).find((ws) => ws.id === id);
		const previous = before.get(id);
		const ids = new Set((previous?.items || []).map((item) => item.id));
		const items = [...(previous?.items || [])];
		for (const item of incoming?.items || []) {
			if (ids.has(item.id)) continue;
			ids.add(item.id);
			items.push(item);
		}
		return {
			id,
			name: incoming?.name || previous?.name || id,
			summary: incoming?.summary || previous?.summary || "",
			items,
			coverage: incoming?.coverage || previous?.coverage || null,
		};
	});
	return {
		...state,
		workstreams: streams,
		sharedContext: page.shared_context || [],
		unattributed: page.unattributed || [],
		nextCursor: page.next_cursor || null,
		captureId: page.capture_id,
		loading: false,
		error: "",
	};
}

export function failPage(state, failure, generation, requestedCursor = null) {
	if (generation !== state.generation || requestedCursor !== state.nextCursor)
		return state;
	const error =
		failure?.status === 400 && failure.message === "identity-mismatch"
			? "Scoped evidence unavailable: the saved project identity could not be verified. Open or resume a Git-backed project, then refresh. Work & review details remain available."
			: failure?.status === 409
				? "Capture changed; refresh to restart paging."
				: failure?.message || "Scoped evidence is unavailable.";
	return {
		...state,
		workstreams: [],
		sharedContext: [],
		unattributed: [],
		nextCursor: null,
		captureId: null,
		loading: false,
		error,
	};
}

export function scopeCoverageLabel(state, coverage, captured) {
	if (state.error) return "Unavailable";
	if (!state.captureId) return "Not captured";
	if (!coverage) return "Coverage unknown";
	return coverageLabel(coverage, captured);
}

export function scopeEmptyMessage(state, coverage) {
	if (state.error)
		return "Scoped evidence is unavailable. Work & review details remain available.";
	if (!state.captureId) return "No scoped page has been captured yet.";
	if (!coverage)
		return "This stream's coverage is unknown in the captured page.";
	return emptyMessage(coverage);
}

export function coverageLabel(coverage, captured) {
	const count = Number.isInteger(captured) ? captured : 0;
	if (!coverage?.total_known) return `${count} captured; total unknown`;
	if (coverage.eligible > count) return `${count} of ${coverage.eligible}`;
	return `${count} captured`;
}

export function emptyMessage(coverage) {
	const reasons = coverage?.omitted_by_reason || {};
	if (Object.keys(reasons).some((reason) => reason.includes("unsupported")))
		return "No scoped evidence captured; unsupported owner evidence was omitted.";
	if (Object.keys(reasons).some((reason) => reason.includes("unavailable")))
		return "No scoped evidence captured; owner evidence was unavailable.";
	if (!coverage?.total_known)
		return "No scoped evidence captured; total unknown because capture is partial.";
	return "No scoped evidence captured in the enumerated owner set.";
}

export function graphEdges(items, workRef) {
	return (items || [])
		.filter(
			(item) =>
				item?.id &&
				item.owner_ref &&
				item.relation !== "shared" &&
				item.relation !== "unattributed" &&
				["selected-work", "other-work"].includes(item.ownership) &&
				(item.owner_ref === workRef ||
					["declared-dependency", "transitive-dependency"].includes(
						item.relation,
					)),
		)
		.map((item) => ({
			from: workRef,
			to: item.id,
			relation: item.relation,
			ownership: item.ownership,
		}));
}
