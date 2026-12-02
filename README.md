# Counterfoil

[![ci](https://github.com/amit1992KO/counterfoil/actions/workflows/ci.yml/badge.svg)](https://github.com/amit1992KO/counterfoil/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)

**Durable projects, disposable model sessions, and a receipt for everything in between.**

Counterfoil is a terminal tool that sits in front of Claude Code, Codex and Gemini CLI. It
keeps project state durable outside any one model session, starts each session from a
previewed, revalidated plan, and writes an exact-byte receipt of what that launch was given.

A counterfoil is the stub an issuer keeps after handing over a receipt. That is the whole
claim: Counterfoil records what was supplied to a model. It never claims the model read it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works.svg" width="960" alt="How Counterfoil works: your project supplies context to Counterfoil, which previews a managed start. Once applied, it launches Claude Code, Codex or Gemini CLI in an isolated Git worktree and writes a receipt of the exact bytes supplied. The provider CLI keeps its own authentication, tools and history. When you run finish, a checked integration candidate brings the work back into the project.">
</picture>

The project outlives every launch, each launch leaves a receipt, and the provider CLI keeps its own authentication, tools and history.

## Why

- Agent tools inject context and forget what they injected.
- Sessions blur across projects.
- "The model saw it" is asserted, never proven.

## What it does

| | |
|---|---|
| **Projects outlive sessions** | Project state, Work and receipts persist across launches; each model session is disposable. Projects that opt into Evergreen entity runtimes get one durable runtime per entity. |
| **Every launch has a receipt** | The exact bytes supplied to that launch. Runtime projections also record what was left out, and why. |
| **Nothing starts by accident** | Opening the Workspace starts no provider. A managed start is previewed first and applied only after fresh validation; a changed source or checkout refuses a stale apply. |
| **Native stays native** | Authentication, tools, permissions and session history stay with the provider's own CLI. Counterfoil does not recreate them. |
| **Finishing is checked** | Provider exit is not finish. A managed work session ends through a checked integration candidate, with exact retry and recovery after an interruption. |

Project, Evergreen entity, invocation and managed work session are defined in the [glossary](CONTEXT.md).

## Quickstart

Python 3.11+ and a POSIX terminal are required; macOS is the exercised development host.

```sh
git clone https://github.com/amit1992KO/counterfoil.git
cd counterfoil
python3 -m pip install 'textual>=8,<9'
python3 -m counterfoil_session.install
export PATH="$HOME/.local/bin:$PATH"
counterfoil doctor     # checks what Counterfoil owns, names the fix for a failure, never checks provider auth
```

Adopt a project once, then enter from its directory:

```sh
cd /path/to/project
counterfoil init .     # creates missing project files and managed entry blocks
counterfoil            # opens the Workspace; starts no provider
counterfoil doctor     # inside a project, also checks the project
```

Private session state stays outside the checkout, in `~/.local/state/counterfoil` by default. A project
that already has a work registry or graph declares its owner first: see the [adoption guide](docs/guide/adoption.md).

> **Permissions.** Claude and Codex launches skip their native approval prompts by default
> (`--dangerously-skip-permissions` and `--dangerously-bypass-approvals-and-sandbox`; Codex also
> runs without its native sandbox). Pass a native permission option after `--` to override it, for
> example `counterfoil claude -- --permission-mode plan`. Gemini and custom adapters keep their
> native defaults. The [CLI guide](docs/guide/cli.md) lists the exact flags. The short AI
> orientation in the work view remains read-only.

## A minute in the terminal

Bare `counterfoil` opens the Workspace, a read-only overview of the current adopted repository and
any you have registered. Opening it starts no provider. Select a project and press **n** to preview
a managed start with an explicit Work item and provider. The preview shows readiness, what will be
supplied and what is omitted. Press **n** again and Counterfoil revalidates, then launches the
provider CLI in an isolated Git worktree. Provider exit is not finish: `counterfoil session finish`
previews a checked integration candidate, and a finish applies only with that preview's exact
digest. Saved sessions work too: **r** resumes one, and **Ctrl+P** in the work view hands the
terminal to Claude or Codex until it exits. Keys are in the [TUI guide](docs/guide/tui.md) and
commands in the [CLI guide](docs/guide/cli.md).

![Counterfoil Workspace start preview for a synthetic project, showing project, Work, loadout and a normalized digest field](docs/images/tui/17-work-session-start.svg)

![Counterfoil Workspace row for a synthetic project, showing a blocked managed lifecycle as local status](docs/images/tui/18-work-session-finish-blocked.svg)

## What Counterfoil refuses to say

Receipts prove local facts. They never stand in for the provider's side of the story ([full statement](docs/concepts/limits.md)).

- **That a model read the context.** A receipt proves the exact supplied bytes, not that a provider received, acknowledged or followed them.
- **That the context fits.** Counterfoil reports exact UTF-8 bytes and a labeled `ceil(bytes / 4)` heuristic; provider system text, tools and history stay unknown.
- **That a green check means the work is right.** `counterfoil check` finds structural problems and source drift; semantic acceptance needs an explicit `counterfoil review`.
- **That something was delivered.** A terminal capture shows local effects only.
- **That the host is hostile-proof.** Path checks assume a trusted same-user machine, and an installed provider does not establish account access.

## Six lenses, not six stages

The method comes from the original WS00–WS05 architecture in [`sources/`](sources/). The six lenses
apply concurrently, never as a pipeline or as six agents; see [the method](docs/concepts/method.md).

| Lens | In one line |
|---|---|
| WS00 Information | Keep source identity and versions; separate observation, report, computation and inference. |
| WS01 Work | State outcome, beneficiary, scope and acceptance first; readiness, approval and execution stay separate. |
| WS02 Inquiry | Investigate consequential uncertainty with named alternatives, a distinguishing observation and a stop condition. |
| WS03 Change | Date every claim; separate observation time from world time before calling anything a change. |
| WS04 Continuity | Resume from authoritative pointers and handoffs; recheck source freshness and reopen affected conclusions. |
| WS05 Learning | Record learning as a scoped candidate; promotion goes through the project's own review workflow. |

## Repository layout

| Path | What it is |
|---|---|
| `counterfoil_session/` | The application: CLI, TUI, sessions, runtime and the local inspector. Tested by `session_tests/`. |
| `counterfoil_harness/` | The reference kernel, written with the Python standard library only. Tested by `tests/`. |
| `protocol/` | Portable agent and host protocol, record contract and domain template. |
| `sources/` | The original WS00–WS05 architecture, preserved byte for byte with a SHA-256 manifest. |
| `docs/` | Guide, concepts, reference, design and archive. |
| `examples/` | Offline examples you can run; they build temporary synthetic projects and start no model. |

## Documentation

- [Documentation index](docs/README.md)
- **Guide:** [TUI](docs/guide/tui.md), [CLI and sessions](docs/guide/cli.md), [adoption](docs/guide/adoption.md), [runtime operations](docs/guide/runtime-operations.md)
- **Concepts:** [method](docs/concepts/method.md), [limits](docs/concepts/limits.md), [design constraints](docs/concepts/design-constraints.md), [project entry](docs/concepts/project-entry.md)
- **Reference:** [module map](docs/reference/modules.md), [provider capabilities](docs/reference/provider-capabilities.md), [verification](docs/reference/verification.md), [grounding](docs/reference/grounding.md), [conformance](docs/reference/conformance.md)
- **Design:** [decisions, specs and research](docs/design/README.md)
- **Archive:** [superseded documents](docs/archive/README.md)

## Status

Version 0.8.0, built and used by one person. The suite is 62 kernel tests and 1,361 session
tests, run on macOS; Linux is not yet verified. Commands, on-disk formats and schema IDs can
still change between versions. The project was developed under the name Astra and renamed
before publication. The screenshots are Textual captures of disposable synthetic projects and
prove local rendering only.

## Development

```sh
python3 -m pip install 'textual>=8,<9' pytest ruff
ruff format --check . && ruff check .
python3 -m unittest discover -s tests      # 62 kernel tests, under a second
python3 -m pytest session_tests -q         # 1,361 session tests, about 17 minutes
```

CI runs the same four commands on macOS with Python 3.11 and 3.14. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Author and license

Built by [Amit Kolton](https://github.com/amit1992KO). Related: [Squad OS](https://github.com/amit1992KO/squad-os), agent teams derived
from a goal and held to evidence. Released under the [MIT license](LICENSE).
