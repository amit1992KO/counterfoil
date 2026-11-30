import assert from "node:assert/strict";
import { test } from "node:test";

import {
	acceptPage,
	coverageLabel,
	emptyMessage,
	failPage,
	graphEdges,
	initialWorkstreamState,
	pageRequest,
	safeText,
	scopeCoverageLabel,
	scopeEmptyMessage,
	selectWork,
	workSelectionEvent,
} from "../../counterfoil_session/web/workstream_state.js";

const page = (ref, ids, nextCursor = null) => ({
	schema: "counterfoil-workstream-page-v1",
	scope: { scope: "work", work_ref: ref, saved_session_id: "saved-1" },
	project_id: "project-1",
	replica_id: "replica-1",
	capture_id: "capture-1",
	workstreams: [
		{
			id: "WS01",
			name: "Work",
			items: ids.map((id) => ({
				id,
				owner_ref: ref,
				ownership: "selected-work",
				relation: "root",
				label: `<${id}>`,
			})),
			coverage: {
				enumerated: 3,
				eligible: 3,
				returned: ids.length,
				omitted_by_reason: nextCursor ? { "page-not-returned": 1 } : {},
				has_more: !!nextCursor,
				total_known: true,
			},
		},
	],
	shared_context: [{ id: "shared", relation: "shared", ownership: "project" }],
	unattributed: [{ status: "unattributed", provider: "codex" }],
	next_cursor: nextCursor,
});

test("scope selection and generation reject stale responses", () => {
	const first = selectWork(initialWorkstreamState(), "file:work-a.json");
	const second = selectWork(first, "file:work-b.json");
	assert.equal(first.scopeLabel, "Selected work · file:work-a.json");
	assert.equal(second.generation, first.generation + 1);
	assert.equal(
		acceptPage(second, page("file:work-a.json", ["old"]), first.generation),
		second,
	);
	assert.equal(
		acceptPage(second, page("file:work-a.json", ["old"]), second.generation),
		second,
	);
	const accepted = acceptPage(
		second,
		page("file:work-b.json", ["new"]),
		second.generation,
	);
	assert.equal(
		accepted.workstreams.find((ws) => ws.id === "WS01").items[0].id,
		"new",
	);
	assert.equal(accepted.sharedContext[0].id, "shared");
	assert.equal(accepted.unattributed[0].status, "unattributed");
});

test("pagination uses backend cursor and appends without duplicate evidence", () => {
	let state = selectWork(initialWorkstreamState(), "file:work-a.json");
	assert.equal(
		pageRequest(state, "project-1", "replica-1", 2).get("cursor"),
		null,
	);
	state = acceptPage(
		state,
		page("file:work-a.json", ["one", "two"], "signed-next"),
		state.generation,
	);
	assert.equal(
		pageRequest(state, "project-1", "replica-1", 2).get("cursor"),
		"signed-next",
	);
	state = acceptPage(
		state,
		page("file:work-a.json", ["two", "three"]),
		state.generation,
		"signed-next",
	);
	assert.deepEqual(
		state.workstreams
			.find((ws) => ws.id === "WS01")
			.items.map((item) => item.id),
		["one", "two", "three"],
	);
	assert.equal(state.nextCursor, null);
});

test("a changed capture or wrong requested cursor cannot append old evidence", () => {
	let state = selectWork(initialWorkstreamState(), "file:work-a.json");
	state = acceptPage(
		state,
		page("file:work-a.json", ["one"], "next"),
		state.generation,
	);
	const before = state;
	const changed = {
		...page("file:work-a.json", ["two"]),
		capture_id: "changed",
	};
	assert.equal(acceptPage(state, changed, state.generation, "next"), before);
	assert.equal(
		acceptPage(
			state,
			page("file:work-a.json", ["two"]),
			state.generation,
			"wrong",
		),
		before,
	);
});

test("identity mismatch clears scoped evidence and reports unavailable coverage", () => {
	let state = selectWork(initialWorkstreamState(), "record:work-a");
	state = acceptPage(
		state,
		page("record:work-a", ["captured"], "next"),
		state.generation,
	);
	state = failPage(
		state,
		{ status: 400, message: "identity-mismatch" },
		state.generation,
		"next",
	);
	assert.equal(state.scope, "work");
	assert.equal(state.workRef, "record:work-a");
	assert.deepEqual(state.workstreams, []);
	assert.deepEqual(state.sharedContext, []);
	assert.equal(state.captureId, null);
	assert.equal(state.nextCursor, null);
	assert.match(state.error, /project identity could not be verified/i);
	assert.equal(scopeCoverageLabel(state, null, 0), "Unavailable");
	assert.match(
		scopeEmptyMessage(state, null),
		/scoped evidence is unavailable/i,
	);
	assert.doesNotMatch(
		scopeEmptyMessage(state, null),
		/no scoped evidence captured/i,
	);
});

test("failed page cannot overwrite a switched work or newer cursor", () => {
	const first = selectWork(initialWorkstreamState(), "record:work-a");
	const switched = selectWork(first, "record:work-b");
	assert.equal(
		failPage(
			switched,
			{ status: 400, message: "identity-mismatch" },
			first.generation,
		),
		switched,
	);
	const captured = acceptPage(
		switched,
		page("record:work-b", ["current"], "next"),
		switched.generation,
	);
	assert.equal(
		failPage(captured, { status: 409, message: "stale" }, captured.generation),
		captured,
	);
	const retried = selectWork(captured, "record:work-b");
	assert.equal(retried.error, "");
	assert.equal(scopeCoverageLabel(retried, null, 0), "Not captured");
});

test("coverage and empty states distinguish known, partial, and unsupported", () => {
	const captured = acceptPage(
		selectWork(initialWorkstreamState(), "record:work-a"),
		page("record:work-a", ["one"]),
		1,
	);
	assert.equal(scopeCoverageLabel(captured, null, 0), "Coverage unknown");
	assert.match(scopeEmptyMessage(captured, null), /coverage is unknown/i);
	assert.equal(
		coverageLabel({ returned: 2, eligible: 5, total_known: true }, 2),
		"2 of 5",
	);
	assert.equal(
		coverageLabel({ returned: 2, eligible: 5, total_known: false }, 2),
		"2 captured; total unknown",
	);
	assert.equal(
		coverageLabel({ returned: 2, eligible: 2, total_known: true }, 2),
		"2 captured",
	);
	assert.match(
		emptyMessage({
			total_known: false,
			omitted_by_reason: { "unsupported-owner-format": 1 },
		}),
		/unsupported/i,
	);
	assert.match(
		emptyMessage({ total_known: false, omitted_by_reason: {} }),
		/unknown/i,
	);
	assert.match(
		emptyMessage({ total_known: true, eligible: 0, omitted_by_reason: {} }),
		/No scoped evidence captured/,
	);
});

test("selection event carries ref and generation; text and graph edges preserve provenance", () => {
	const event = workSelectionEvent("record:work-a", 7);
	assert.equal(event.type, "counterfoil:work-selection");
	assert.deepEqual(event.detail, { workRef: "record:work-a", generation: 7 });
	assert.equal(
		safeText("<img src=x onerror=alert(1)>"),
		"<img src=x onerror=alert(1)>",
	);
	assert.deepEqual(
		graphEdges(
			[
				{
					id: "selected",
					owner_ref: "record:work-a",
					ownership: "selected-work",
					relation: "root",
				},
				{
					id: "shared",
					owner_ref: "record:shared",
					ownership: "project",
					relation: "shared",
				},
				{
					id: "other",
					owner_ref: "record:other",
					ownership: "other-work",
					relation: "declared-dependency",
				},
			],
			"record:work-a",
		),
		[
			{
				from: "record:work-a",
				to: "selected",
				relation: "root",
				ownership: "selected-work",
			},
			{
				from: "record:work-a",
				to: "other",
				relation: "declared-dependency",
				ownership: "other-work",
			},
		],
	);
});
