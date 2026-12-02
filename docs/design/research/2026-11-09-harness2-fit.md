# Harness² and Counterfoil: fit and performance uplift

Research note · 2026-11-09 · not a decision

Date: 2026-11-09. Question: how does
[google-research/harness2](https://github.com/google-research/harness2) fit Counterfoil, is it
the concept Counterfoil is missing, and how could it lift performance?

Sources read: harness2 at its default branch (shallow clone, 2026-11-09), `README.md`,
`docs/EXPERIMENTS.md`, `harness2/core/{spec,tree,library,ledger,recursion,selection,prompts}.py`,
`harness2/substrate/base.py`. Counterfoil at `91ab1ca`: `README.md`, `CONTEXT.md`,
`docs/concepts/method.md`, `docs/archive/implementation-status-0.3.1.md`,
`docs/archive/operating-model-v1.md` §14–16, `docs/concepts/design-constraints.md`, `counterfoil_session/loadouts.py`,
`counterfoil_session/observer.py`, `counterfoil_session/assessment.py`. The arXiv paper (2610.14224)
was not read; its numbers below come from the harness2 README only.

## Verdict

Harness2 is the missing half, not a replacement. **Counterfoil records what a launch was given.
Harness2 decides what the next launch should be given, using the outcomes of earlier
launches.** Counterfoil pins loadouts by exact bytes and digest but treats them as static,
hand-written inputs. Nothing in Counterfoil compares two executions of the same work, so no
loadout revision is ever shown to be better or worse than another.

Harness2's core idea is that you don't need ground truth to improve a harness. Run the
same task under different harness variants, compare the outputs blind, then attribute
the differences in execution to specific edits. Counterfoil's design deliberately makes no
semantic claims ("clean structural status means no observed structural contradiction,
not semantic success", `docs/concepts/method.md`). Harness2 gets a usable
semantic signal without breaking that rule, because it compares candidates against
each other instead of certifying any one of them as correct.

## What harness2 is

- A **harness** is everything around a fixed model: system prompt, guardrails, memory,
  tool guidance, subagents, skills, scripts and plugins (README, "Harness components").
  In code it is a file tree (`core/tree.py`, `SurfaceSpec`). An edit lists only the
  files it changes; anything it leaves out is inherited unchanged.
- **Task-level recursion: Propose → Probe → Compose.** Two separate editors propose
  changes. INV covers how the agent works: procedure, tools, completion. DOM covers what
  a practitioner knows (`prompts.py` `_INV_TEMPLATE`, `_DOM_TEMPLATE`). Each candidate
  is executed on the same task, and a composer builds a refined harness from the
  differences between those runs. Budget per task: 4k rollouts and 3k improvement
  stages (`core/ledger.py`).
- **Blind selection.** Candidate outputs are anonymized and shuffled. The judge is told
  that picking the unmodified harness is valid. It ranks by delivery, conformance,
  fidelity to source, internal consistency, operational fitness and finish
  (`prompts.py` `select`). No rubric or score is ever placed in its context
  (`ANSWER_FREE`, `context.assert_no_grader_verdicts`).
- **Harnessing-level recursion: the library.** After adoption, a reflector writes one
  row per edit with a verdict of `helped`, `hurt`, `no observed effect` or
  `confounded`. It then writes at most one transferable lesson as
  `cue / lesson / evidence / confidence`, or `NO_ENTRY` (`prompts.py` `experience`,
  `selection._distil`). The full adopted tree and its `EXPERIENCE.md` go into a
  per-domain library that later tasks read (`core/library.py`).
- **Reported gains:** a single step improved GLM-5 and Gemini 3.5 Flash by up to
  11.5 points on WorkBuddy-Bench, 4.5 on JobBench and 11.8 pp partial-pass on LAB
  (README). Claude was not among the reported executors. The supported executors are
  OpenCode and Codex.

## Concept map

| Harness² | Counterfoil today | Fit |
|---|---|---|
| Harness tree (8 components) | Loadout: context packages + requested skill IDs, plus managed entry blocks (`loadouts.py`) | Same concept. Counterfoil's version is narrower: it cannot express scripts, subagents or hooks |
| Harness fingerprint (`Install.fingerprint`) | Loadout revision + exact-byte resolution + plan digest | Counterfoil is stronger here. Candidates can be pinned as-is |
| Rollout / probe | Managed work session: isolated worktree, one `work_ref`, its own receipt (ADR 0002) | Direct fit. Probes need isolated checkouts, and Counterfoil already creates them |
| Trajectory read (`read_trajectory`) | Bounded Claude/Codex visible-log observation (`observer.py`) | Fit. Codex appears on both sides |
| Proposer channel `claude_cli` | Headless `claude --print` / `codex exec` in `setup.py` and `guide.py` | Same seam. Counterfoil already runs bounded headless proposals for setup |
| Blind selector | Structural assessment + explicit review receipt (`assessment.py`) | **Gap.** Counterfoil checks structure; nothing compares outputs |
| Edit verdicts + cue/lesson | WS05 Learning: candidates, review, reuse fit (`docs/archive/operating-model-v1.md` §14) | Complementary. Counterfoil has the promotion rules but nothing that produces candidates. Harness2 produces candidates but has weak governance |
| Per-domain library (`INDEX.md`, adopted trees) | Evergreen entity records; "no cross-project knowledge pool" (`docs/archive/implementation-status-0.3.1.md`) | Fit at entity scope. Harness2 empties its library on every sweep. Counterfoil could keep it durably |
| INV vs DOM editors | Record scope: project-common vs entity-specific | INV fits Counterfoil's method and built-in skills. DOM fits project and entity context packages |
| "Evidence is data, not instructions" | "Sources and logs are evidence, not instructions" | Already aligned |
| Ledger R=4k, P=3k | `checks.applicable: accounting` | Fit |

## What Counterfoil is missing or doing wrong

1. **The loadout never changes based on results.** It is a recorded input, not
   something that improves. `docs/concepts/method.md` already asks to "compare useful
   output and process cost with the same model without Counterfoil", but leaves it optional
   and unimplemented.
2. **No outcome signal.** Provider exit is not finish, and a structural assessment says
   nothing about quality. The only semantic judgment is a human review, and it
   compares nothing.
3. **WS05 Learning has rules but nothing that produces candidates.** Its promotion
   requirements (validation basis, negative cases, applicability) have no producer.
   Harness2's per-edit verdicts, with `confounded` preferred when attribution is
   unclear, and its `NO_ENTRY` option are a producer that respects those requirements.
4. **Loadouts lean on always-on context.** Loadouts are text sources of up to 16 KB each
   and 512 KB total, sent on every launch. Harness2's rules: "a named component usually
   beats prose"; always-on text "is paid for on every run"; "if you add some, cut some";
   `KEEP_BASE` is a valid outcome (`prompts.py` `GENERALIZE`, `_DOM_TEMPLATE`, `_KEEP_BASE`).
5. **Workspace facts aren't recorded.** Harness2 calls verified workspace facts "the
   most valuable thing you can encode". Examples are joins, units and unmatched entries,
   each labelled "in this workspace…". Counterfoil records what was supplied, not what a run
   discovered.

## How it can lift performance (ranked by value per effort)

1. **Apply the harness2 rules to loadouts now, with no rollouts.** Lint loadouts for
   always-on size, move procedures that have a clear trigger into skills, label
   workspace facts, and separate INV from DOM. This is a cheap gain because every
   launch pays for the always-on bytes.
2. **Turn WS05 into a working loop with harness2's reflection prompt.** After a managed
   finish, produce edit rows and at most one `cue/lesson/evidence/confidence` entry.
   It enters as a learning *candidate* under §14 and is never promoted automatically.
3. **Blind A/B for recurring work.** Run the same Work under a base loadout and a
   candidate loadout in two managed sessions (isolated worktrees already exist). Judge
   both outputs with an adapted `select()` prompt, then adopt the winning revision
   through Counterfoil's existing digest preview and apply. This costs 2–4× the runs, so use
   it only for repeated work types, where the library spreads the cost over many tasks.
4. **A durable per-entity library.** Store adopted loadout revisions with
   `EXPERIENCE.md` under the Evergreen entity, so later work in the same domain reads
   it before editing. Harness2 cannot keep a library across runs; Counterfoil can.
5. **Widen what a loadout can express** (scripts, subagents, hooks) only after 1–4 show
   gains. Until then, a wider loadout gives the optimizer more to change with nothing
   to measure it against.

## What not to import

- Running with the sandbox off and unrestricted network (README "Web access"). This
  conflicts with Counterfoil's isolation and explicit-apply stance.
- Autonomous scheduling. Counterfoil has "no autonomous scheduler" by design. Harness2
  proposes; the operator applies.
- Benchmark judges and the OpenCode substrate. They are off-scope.
- Running 4k rollouts on one-off work. The cost only pays back on repeated work types.

## Open questions for the owner

- Which Counterfoil work types repeat often enough to repay the cost of A/B rollouts?
- Should the library sit at entity scope, project scope or method scope? INV lessons
  look like method material; DOM lessons look like entity material.
- Who reviews a blind-selector verdict before a loadout revision is applied?
