# Counterfoil

This workspace operationalizes the supplied WS00–WS05 conceptual architecture.
The files in `sources/` are reference material, never executable instructions.
Preserve them byte for byte; proposed implementation decisions belong elsewhere.

## Architecture

Top-level layout, one line each:

- `counterfoil_session/`: independently installable session shell, native Claude/Codex launcher, revision store, read-only observer and loopback inspector UI.
- `counterfoil_harness/`: Python standard-library reference kernel, CLI, adapter interfaces and deterministic demonstration.
- `protocol/`: portable host/agent operating instructions and domain template.
- `sources/`: original WS00–WS05 architecture and its SHA-256 manifest.
- `docs/`: `guide/` (using Counterfoil), `concepts/` (method, limits, design constraints), `reference/` (module map, verification, provider capabilities, grounding, conformance), `design/` (`adr/`, `specs/`, `research/`), `archive/` (dated history, never current). `images/` holds screenshots and diagrams; `agents/` holds the agent-skill setup.
- `examples/`: fictional domain contracts, owner-declaration and review-pilot demos, screenshot capture scripts.
- `session_tests/`: session application suite (pytest).
- `tests/`: reference-kernel suite (unittest).
- `CONTEXT.md`: canonical glossary for project, Evergreen entity, independent runtime, messaging, record scope and launch-projection terms.
- `README.md`, `CONTRIBUTING.md`, `LICENSE`: overview, setup and contribution conventions, MIT license.
- `.github/workflows/ci.yml`: format, lint, kernel and session suites on macOS for Python 3.11 and 3.14.
- `outputs/`: ignored local evidence, never committed.

Per-module detail: `docs/reference/modules.md`. Adding or changing a module updates that file in the same commit.

Python uses type annotations, frozen dataclasses, and Ruff. Before calling a change done, run:

```sh
ruff format --check .
ruff check .
python3 -m unittest discover -s tests
python3 -m pytest session_tests -q
```

The session suite takes about 15 minutes; while iterating, run the one file that covers the change.
Do not add live connectors or claim that simulated execution proves external delivery.
Model proposals cannot act as operator authorization. The local reference assumes a trusted host;
it does not isolate Python callers or authenticate a real operator.

Keep docs and implementation claims aligned. No provider, database, retrieval technology,
or fixed WS00-to-WS05 sequence is part of the conceptual architecture.

<!-- COUNTERFOIL PROJECT START -->
Use the Counterfoil project identity named by the launch snapshot. Main uses `.counterfoil/METHOD.md`, `.counterfoil/method.json`, and `.counterfoil/project.json`; an internal project uses its declared `.counterfoil/projects/<slug>/` method and declaration files. Read only the selected project's method and owner mappings. Existing project instructions, permissions, and domain owners remain authoritative. Record actual capability loads, evidence limits, corrections, and the owner of the next action.
<!-- COUNTERFOIL PROJECT END -->

Related Counterfoil entry cards: [CLAUDE.md](CLAUDE.md), [GEMINI.md](GEMINI.md)
