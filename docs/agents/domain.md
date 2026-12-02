# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Before exploring, read these

- **`CONTEXT.md`** at the repo root: the canonical glossary (project, Evergreen entity, independent runtime, messaging, record scope, launch-projection terms). This repo uses `CONTEXT.md` in the role the skills call `GLOSSARY.md`; do not create a separate `GLOSSARY.md`.
- **`docs/design/adr/`**: read ADRs that touch the area you're about to work in (0001 independent runtime per Evergreen entity, 0002 managed work sessions, 0003 the launch environment binds a session and mismatches refuse rather than fall back).

If either is missing, **proceed silently**. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) adds terms to `CONTEXT.md` and new ADRs to `docs/design/adr/` when they actually get resolved.

`sources/` holds the original WS00–WS05 reference material. Read it as reference only and never edit it (it is preserved byte for byte, see `AGENTS.md`).

## File structure

Single-context repo:

```
/
├── CONTEXT.md
├── docs/design/adr/
│   ├── 0001-independent-runtime-per-evergreen-entity.md
│   ├── 0002-managed-work-sessions.md
│   └── 0003-launch-environment-binds-never-falls-back.md
├── counterfoil_harness/
└── counterfoil_session/
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in `CONTEXT.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0002 (managed work sessions), but worth reopening because…_
