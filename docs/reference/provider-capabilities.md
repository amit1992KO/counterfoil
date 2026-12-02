# Provider capability ownership

This page says which capabilities belong to the provider and which belong to Counterfoil, so that no one rebuilds a provider feature inside Counterfoil. It is the deletion gate for provider integration work, and it records the version-pinned baseline behind each decision.

Evergreen runtime identity, scoped projections, record/message continuity, invocation attribution and receipts are Counterfoil-owned primitives. They do not replace provider-native sessions, history, streaming, approvals, authentication, tools, subagents, compaction, checkpoints or permissions. The default runtime path opens a local terminal for an operator to invoke an already authenticated subscription CLI. It runs no API or provider process.

Counterfoil adapts provider-native behavior. It does not implement a second provider session, history, event stream, approval engine, authentication flow, tool runner, subagent manager, compactor or checkpoint system. Provider-specific configuration and instruction discovery is also a boundary: Counterfoil does not infer it from a binary name, and it does not recreate it when the installed adapter surface is unproven.

`capabilities_for(provider, version)` in `counterfoil_session/provider_capabilities.py` returns a frozen, declarative manifest.

- A `native` capability is provider-owned and has decision `delegate`.
- A `counterfoil` capability is Counterfoil-owned and may have decision `build`.
- An `unsupported` capability has decision `fallback`. The caller must report the limitation or use a fresh native session. Unsupported never permits emulating the provider.

The `verified` flag means the ownership and installed adapter surface were verified. It does not claim successful model behavior. Cross-runtime private-context isolation is false for every baseline below, because no A-private -> B sentinel test has been run.

## Managed-session skill evidence

The bundled `counterfoil-work-session` skill is a Counterfoil-owned, versioned input to a managed launch. Its installer copy and launch receipt pin exact bytes and SHA-256.

For a project-defined skill, `selected` means the loadout requested it. `supplied` means Counterfoil included pinned text in the rendered launch input. Neither establishes provider-native discovery, loading, invocation or instruction compliance. `loaded`, `called` or `applied` needs separate exact provider-native evidence. When that evidence is absent, activation is **unknown**. A discoverable or missing skill is never silently upgraded to supplied. The version-pinned provider matrix below is a dated adapter baseline, not a fresh provider probe.

Managed work-session start and finish are Counterfoil-owned local Git and lifecycle operations. Counterfoil does not own provider history and does not treat provider exit as finish. A local-only finish says nothing about a remote. Remote-required publication needs its own checked non-force push and receipt. Authenticated Work and project inspector pages show bounded local projection and source coverage, not model cognition or delivery. For the overall boundary, see [limits](../concepts/limits.md).

## Installed baseline

The probes ran on 2026-09-22 at `2026-09-22T00:04:36+03:00`. They invoked no model, login flow, authentication-state query or provider configuration change.

| Provider | Version evidence | Installed-surface evidence | Result |
|---|---|---|---|
| Codex | `codex --version` -> `codex-cli 0.155.1` | `codex app-server --help`; `codex app-server generate-json-schema --out <temporary-directory>` | app-server stdio and JSON Schema available |
| Claude Code | `claude --version` -> `2.1.257 (Claude Code)` | `claude --help` | native CLI flags and commands available, including `--setting-sources` and `CLAUDE.md auto-discovery` |
| Gemini CLI | `command -v gemini` -> no path | No version/help/schema probe was possible | unsupported and unverified locally |
| Other adapters | `command -v opencode` and `command -v aider` -> no path | No probe was attempted after absence was established | unsupported and unverified locally |

The complete generated Codex schema bundle was 697,192 bytes with SHA-256
`f1f3591667d8dcf77352c04be5d0667153e492d1a378e4205d69e9af6f31c0c3`.
The bounded fixture retains the digest, size, and only the method/type witnesses used
by this decision. It does not copy provider runtime logic.

Local fixtures:

- [`codex-0.155.1.json`](../../session_tests/fixtures/providers/codex-0.155.1.json)
- [`claude-2.1.257.json`](../../session_tests/fixtures/providers/claude-2.1.257.json)
- [`gemini-unavailable.json`](../../session_tests/fixtures/providers/gemini-unavailable.json)

Authoritative documentation checked on 2026-09-22:

- [Codex App Server](https://developers.openai.com/codex/app-server)
- [Codex subagents](https://developers.openai.com/codex/subagents)
- [Codex AGENTS.md discovery](https://developers.openai.com/codex/agent-configuration/agents-md)
- [Claude Code CLI reference](https://docs.anthropic.com/en/docs/claude-code/cli-reference)
- [Claude Code checkpointing](https://code.claude.com/docs/en/checkpointing)
- [Gemini CLI documentation](https://geminicli.com/docs/)

Documentation establishes advertised availability. The version/help/schema fixture
establishes the installed adapter surface. Both are required before a capability is
marked native.

## Build, delegate, fallback matrix

Proof abbreviations in the matrix are exact references:

- `C-app`: Codex App Server official page + `codex-0.155.1.json`.
- `C-sub`: Codex subagents official page + `codex-0.155.1.json`.
- `C-instructions`: Codex AGENTS.md discovery page + `codex-0.155.1.json`.
- `A-cli`: Claude Code CLI reference + `claude-2.1.257.json`.
- `A-checkpoint`: Claude checkpointing page + `claude-2.1.257.json`.
- `G-doc`: Gemini CLI documentation + `gemini-unavailable.json`.
- `Design/test`: the accepted design's Provider-native ownership section + the exact
  local probe `python3 -m unittest session_tests.test_provider_capabilities.ProviderCapabilitiesTests.test_only_declared_counterfoil_fields_can_be_built -v`.

| Provider/version | Capability | Status; owner; decision | Transport | Official source + local probe |
|---|---|---|---|---|
| Codex 0.155.1 | Session identity | native; provider; delegate | app-server | C-app: `thread/start` |
| Codex 0.155.1 | Continuation | native; provider; delegate | app-server | C-app: `thread/resume` |
| Codex 0.155.1 | Conversation history | native; provider; delegate | app-server | C-app: `thread/items/list`, `thread/turns/list` |
| Codex 0.155.1 | Streaming events | native; provider; delegate | app-server | C-app: `item/started`, `item/completed`, `turn/completed` |
| Codex 0.155.1 | Approvals and permission controls | native; provider; delegate | app-server | C-app: `item/commandExecution/requestApproval` |
| Codex 0.155.1 | Authentication | native; provider; delegate | app-server | C-app: `account/read`, `account/login/start` |
| Codex 0.155.1 | Tools, skills, apps, and process execution | native; provider; delegate | app-server | C-app: `item/tool/call`, `skills/list`, `app/installed`, `command/exec` |
| Codex 0.155.1 | Subagents | native; provider; delegate | app-server | C-sub: `CollabAgentToolCallThreadItem`, `SubAgentActivityThreadItem` |
| Codex 0.155.1 | Compaction and checkpoints | native; provider; delegate | app-server | C-app: `thread/compact/start`, `thread/revert`, `thread/rollback` |
| Codex 0.155.1 | Headless transport | native; provider; delegate | app-server | C-app: app-server `stdio://` help surface |
| Codex 0.155.1 | Instruction/configuration discovery | unsupported; provider; fallback | none | C-instructions: officially documented, but no installed app-server discovery witness was captured |
| Codex 0.155.1 | Cross-runtime private-context isolation | unsupported; provider; fallback | none | C-app: no isolation proof in docs or fixture |
| Claude 2.1.257 | Session identity | native; provider; delegate | claude-cli | A-cli: `--session-id` |
| Claude 2.1.257 | Continuation | native; provider; delegate | claude-cli | A-cli: `--resume`, `--continue` |
| Claude 2.1.257 | Conversation history | native; provider; delegate | claude-cli | A-cli: resumed native conversation |
| Claude 2.1.257 | Streaming events | native; provider; delegate | stream-json | A-cli: stream JSON input/output flags |
| Claude 2.1.257 | Approvals and permission controls | native; provider; delegate | permission-mode | A-cli: `--permission-mode` |
| Claude 2.1.257 | Authentication | native; provider; delegate | claude-cli | A-cli: `auth` command |
| Claude 2.1.257 | Tools, skills, plugins, and process execution | native; provider; delegate | claude-cli | A-cli: `--tools`; native configuration discovery documented |
| Claude 2.1.257 | Subagents and background agents | native; provider; delegate | claude-cli | A-cli: `--agents`, `--background` |
| Claude 2.1.257 | Compaction and checkpoints | native; provider; delegate | claude-session | A-checkpoint: `--autocompact`, native checkpoint/history docs |
| Claude 2.1.257 | Headless transport | native; provider; delegate | claude-print | A-cli: `--print`, stream JSON |
| Claude 2.1.257 | Instruction/configuration discovery | native; provider; delegate | claude-cli-discovery | A-cli: `--setting-sources`, `CLAUDE.md auto-discovery` |
| Claude 2.1.257 | Cross-runtime private-context isolation | unsupported; provider; fallback | none | A-cli: no isolation proof in docs or fixture |
| Gemini uninstalled | Session identity | unsupported; provider; fallback | none | G-doc: advertised; executable absent |
| Gemini uninstalled | Continuation | unsupported; provider; fallback | none | G-doc: session/history advertised; executable absent |
| Gemini uninstalled | Conversation history | unsupported; provider; fallback | none | G-doc: session/history advertised; executable absent |
| Gemini uninstalled | Streaming events | unsupported; provider; fallback | none | G-doc: headless/ACP advertised; executable absent |
| Gemini uninstalled | Approvals and permission controls | unsupported; provider; fallback | none | G-doc: policy engine advertised; executable absent |
| Gemini uninstalled | Authentication | unsupported; provider; fallback | none | G-doc: authentication advertised; executable absent |
| Gemini uninstalled | Tools, skills, extensions, and process execution | unsupported; provider; fallback | none | G-doc: tools/skills/extensions advertised; executable absent |
| Gemini uninstalled | Subagents | unsupported; provider; fallback | none | G-doc: subagents advertised; executable absent |
| Gemini uninstalled | Compaction and checkpoints | unsupported; provider; fallback | none | G-doc: checkpointing and rewind advertised; executable absent |
| Gemini uninstalled | Headless transport | unsupported; provider; fallback | none | G-doc: headless and ACP advertised; executable absent |
| Gemini uninstalled | Instruction/configuration discovery | unsupported; provider; fallback | none | G-doc: `GEMINI.md` advertised; executable absent |
| Gemini uninstalled | Cross-runtime private-context isolation | unsupported; provider; fallback | none | G-doc: no local isolation proof |
| Any provider | Project/replica/runtime identity | counterfoil; Counterfoil; build | counterfoil-runtime-registry | Design/test |
| Any provider | Scoped projection | counterfoil; Counterfoil; build | counterfoil-launch-projection | Design/test |
| Any provider | Record/message continuity | counterfoil; Counterfoil; build | counterfoil-runtime-store | Design/test |
| Any provider | Invocation attribution | counterfoil; Counterfoil; build | counterfoil-invocation-receipt | Design/test |
| Any provider | Cross-provider normalization | counterfoil; Counterfoil; build | counterfoil-event-view | Design/test |
| Any provider | Receipts | counterfoil; Counterfoil; build | counterfoil-receipt-store | Design/test |

Provider versions not listed in the exact manifest and unknown providers receive an
unsupported provider surface. The Counterfoil-owned rows remain available because their
ownership does not transfer when a provider changes.

`session_tests.test_provider_capabilities.ProviderCapabilitiesTests.test_every_baseline_decision_has_appropriate_evidence`
enforces non-empty official and local proof for every baseline build, delegate, and
fallback row, as well as the status, owner, transport, and verification invariants for
each decision.

## Deletion gate

Every later provider change must name the exact `ProviderCapabilities` field it uses.

1. If the field is `native`, call the named provider transport and preserve its native
   identity and events.
2. If the field is `unsupported`, report the limitation or start a fresh provider
   conversation behind a Counterfoil receipt. Do not add an emulation.
3. Only a field with owner `counterfoil` and decision `build` permits a new Counterfoil
   implementation.
4. A proposed Counterfoil module that owns provider session/history, event streaming,
   approvals, authentication, tools/processes, subagents, compaction, checkpoints, or
   provider instruction discovery fails review and is deleted from the plan and code.
5. A provider upgrade requires a new version fixture and documentation check before
   any capability becomes native. Never infer support from the executable name.

Native continuation alone never proves private-context isolation. Until an adapter
passes the cross-runtime sentinel acceptance test, a runtime-focus change must use a
fresh native provider conversation with a receipt-bound handoff.
