
<!-- ASTRA PROJECT START -->
Use the Astra project identity named by the launch snapshot. Main uses `.astra/METHOD.md`, `.astra/method.json`, and `.astra/project.json`; an internal project uses its declared `.astra/projects/<slug>/` method and declaration files. Read only the selected project's method and owner mappings. Existing project instructions, permissions, and domain owners remain authoritative. Record actual capability loads, evidence limits, corrections, and the owner of the next action.
<!-- ASTRA PROJECT END -->

Related Astra entry cards: [AGENTS.md](AGENTS.md), [GEMINI.md](GEMINI.md)

Current runtime entry and recovery: [Evergreen runtime operations](docs/EVERGREEN-RUNTIME-OPERATIONS.md).

## Agent skills

### Issue tracker

GitHub Issues on `example-org/example-repo` via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: root `CONTEXT.md` glossary plus `docs/adr/`. See `docs/agents/domain.md`.
