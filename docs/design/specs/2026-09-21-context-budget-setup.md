# Counterfoil context budget and headless project setup

Status: implemented · 2026-09-21 · Shipped in 0.7.0

## Outcome

An operator can see the exact size of the Counterfoil-managed prompt before a native launch and can
start a project-local, headless setup proposal from the CLI or TUI. The setup model may inspect a
bounded, pinned inventory and propose changes, but only Counterfoil's deterministic preview/apply path
may update managed project files.

## Context model

Counterfoil must keep these surfaces distinct:

1. **Embedded** — bytes Counterfoil places in the native launch prompt, including the current method,
   `.counterfoil/METHOD.md`, declared context contents, association fields and purpose.
2. **Represented** — project files whose normalized fields are represented in the prompt, but
   whose complete bytes are not embedded (`.counterfoil/project.json`, `.counterfoil/method.json`).
3. **Provider discovery** — root `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md`; the native provider
   may discover them according to its own trust and instruction rules.
4. **Provider owned / unknown** — provider system instructions, tool schemas/results, skill
   catalogs and bodies, conversation history, later repository reads and output reserve.

The budget report measures only the exact rendered Counterfoil prompt. It reports UTF-8 bytes and a
model-independent heuristic of `ceil(bytes / 4)` tokens. The heuristic is never called exact.
No model window, warning percentage or provider default may be invented. When an operator supplies
an input allocation, Counterfoil may report `within-estimate` or `exceeds-estimate`; neither status means
the complete provider context fits.

The report uses schema `counterfoil-context-budget-v1` and includes the exact session/project/method
identity, prompt measurement, source transport metadata, capability lifecycle, excluded surfaces
and warnings. Source rows are not presented as an additive total because represented and embedded
content overlap and the prompt adds framing.

Capability states remain evidence states, not filesystem inference:

- available: unknown unless a host supplies explicit availability evidence;
- selected/required/declared: operator or owner assertions;
- loaded/called: observed provider evidence under the existing assessment contract;
- applied/validated: outcome evidence, never inferred from a skill name.

## Setup scope

Version 1 configures one already-adopted project. An unadopted project must first use the existing
bootstrap/init path; the TUI may lead directly from bootstrap success into setup. Setup never
installs Counterfoil, providers or skills, modifies home-directory configuration, authenticates an
account, copies credentials, changes connector registrations or performs external delivery.

The setup workflow is:

1. Build a deterministic bounded inventory and context-budget report.
2. Run an optional short-lived Claude or Codex process in a read-only, noninteractive mode to
   return a strict proposal. Provider `off` returns a deterministic local proposal.
3. Validate the proposal as data. Unknown fields, commands, unsafe paths and oversized values are
   refused.
4. Produce an exact preview plan with before/after hashes, source pins, omissions, conflicts,
   owner-mapping recommendations, limits and a canonical plan digest. Preview writes no project
   files.
5. Apply only after a separate operator action naming the expected plan digest. Recheck every pin
   under the project lock, journal the exact transaction, atomically write allowlisted files,
   validate, then remove the journal.

The model may propose whole managed-block bodies, not whole files. Counterfoil owns insertion/replacement
between exactly one pair of markers:

```text
<!-- COUNTERFOIL LOCAL SETUP START -->
...
<!-- COUNTERFOIL LOCAL SETUP END -->
```

Allowed targets are `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `.counterfoil/SETUP.md`. Existing bytes
outside the managed block, including line-ending style, must remain unchanged. Missing, unmatched
or duplicate markers, symlinks, non-UTF-8 files, unsafe/secret-like source references and oversized
files fail closed. Existing Counterfoil adoption bridges must remain valid.

Owner-mapping changes are proposal-only in version 1. The setup model cannot change
`.counterfoil/project.json`; authority changes require a future explicit migration contract.

## Headless provider boundary

The setup runner is separate from interactive `launch()`. It uses fixed tested argument vectors,
the exact project cwd, standard input disabled, read-only/plan isolation, bounded stdout/stderr and
a timeout. It supports native Claude and Codex only; custom adapters and Gemini are excluded.
Returned text is untrusted data and must satisfy the strict proposal schema. Receipts distinguish
prepared, supplied, exited and validated without claiming the provider read or obeyed instructions.

## CLI and TUI

CLI:

```text
counterfoil context PROJECT --budget --session SESSION [--input-budget-tokens N] --json
counterfoil setup propose PROJECT --provider claude|codex|off --session SESSION --json
counterfoil setup preview PROJECT --proposal FILE --json
counterfoil setup apply PROJECT --plan FILE --expected-plan-digest DIGEST
```

Budget commands require an exact session or `COUNTERFOIL_SESSION_ID`; they never choose the newest
session. Session/project identity mismatch is refused. Existing `counterfoil context` behavior remains
compatible.

The TUI extends the project-context screen with exact prompt bytes, heuristic tokens, optional
allocation status, source transport, capability-state counts and excluded-surface warnings. The
provider chooser repeats the Counterfoil-only estimate. `/setup` opens a responsive setup screen. Headless
generation runs asynchronously, exact changes and omissions are scrollable, and apply is a separate
explicit action confirmed with the displayed plan-digest prefix. No screen opening launches a
provider or writes a project.

## Recovery and concurrency

The private ignored journal is `.counterfoil/state/.setup-apply.json`. While it exists, project loading
fails closed so launches cannot observe a partially updated card set. Recovery requires the same
plan digest. Every target must match either its journaled before or after hash; otherwise Counterfoil
preserves the journal and user bytes and refuses. Rollback removes a newly created target only when
its current bytes still match the journaled after bytes. Concurrent apply attempts have one winner.

## Acceptance

- Exact prompt bytes match the immutable launch snapshot.
- ASCII, Hebrew and emoji estimates use the documented heuristic without claiming tokenizer
  precision.
- No allocation produces `not-evaluated`; supplied allocations produce only estimate statuses.
- Entry cards and skill/provider surfaces remain visibly outside the measured Counterfoil prompt.
- Setup preview and setup-screen opening make no project writes.
- Malformed/oversized provider output and unsafe paths make no project writes.
- Non-managed bytes, CRLF and file modes are preserved.
- Any changed project, method, manifest, target or admitted source pin stales the plan.
- Owner recommendations never mutate the manifest.
- CLI and TUI use the same services and compact setup/context views fit at 60x20.
- Documentation and synthetic screenshots disclose measured and unknown surfaces.

## Limits

This release does not provide provider tokenizer telemetry, a complete active-context measurement,
whole-repository semantic retrieval, global skill installation, machine setup or autonomous
background action. A budget report is a preflight instrument, not proof of model attention,
compliance or task completeness.
