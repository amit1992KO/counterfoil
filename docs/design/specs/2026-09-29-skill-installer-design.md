# Skill installer — design

Status: approved 2026-09-29. This is build 2 of 3 adopted from a review of an existing session CLI
(internal analysis, not published). Build 1
(session finder, PR #10) is merged. Build 3 (resumable doctor) gets its own spec.

## Problem

The bundled `counterfoil-work-session` skill reaches a model only when Counterfoil launches that model
and supplies the skill text (`session_orchestration.py:442`). A worker started outside Counterfoil
never sees the skill. That includes a multiplexer pane, a headless `claude -p`, or any worker
that binds itself with `counterfoil worker register --self`. Each provider already discovers skills
natively from its own skills directory. Counterfoil should deliver the skill there, so discovery
stays with the provider (the `docs/reference/provider-capabilities.md` boundary: instruction and
configuration discovery is delegated, never recreated). Counterfoil must also never clobber a skill
the user owns.

## Goals

1. Every `counterfoil install` places the exact bundled skill bytes in each installed provider's
   user-level skills directory.
2. A user-owned or locally edited skill with the same name is never overwritten; it is
   reported instead.
3. The install receipt records, per provider, which bytes (by sha256) are in place and what
   happened.

## Non-goals

- Project-level installs, or installing skills other than `counterfoil-work-session`.
- Gemini: its executable is not installed.
- An uninstall command, and legacy-name cleanup (Counterfoil has no earlier skill names).
- Any claim that a provider loaded or followed the skill. Placement is not activation.

## Targets

| Provider | Skills root | Installed when |
|---|---|---|
| claude | `$CLAUDE_CONFIG_DIR/skills`, else `~/.claude/skills` | the parent config dir (`$CLAUDE_CONFIG_DIR` or `~/.claude`) exists |
| codex | `$CODEX_HOME/skills`, else `~/.codex/skills` | the parent config dir (`$CODEX_HOME` or `~/.codex`) exists |

The skill lives at `<root>/counterfoil-work-session/`. A missing `skills` directory is created with
mode 0755 when its parent config dir exists. A missing config dir means the provider is
reported as `provider-absent`, and nothing is created. A relative `CODEX_HOME` or
`CLAUDE_CONFIG_DIR` is refused and reported as `provider-absent`, because the install has no
project to resolve it from.

## Ownership marker

`<root>/counterfoil-work-session/.counterfoil-managed.json` holds:

```json
{"schema": "counterfoil-managed-skill-v1", "name": "counterfoil-work-session", "version": "1", "sha256": "<hex of SKILL.md bytes>"}
```

`SKILL.md` stays byte-identical to the bundled file, so its digest equals the value
`builtin_skill.load(...).sha256` reports.

## Outcomes

The installer checks these in order; the first match wins.

| State at `<root>/counterfoil-work-session` | Outcome | Writes |
|---|---|---|
| Absent | `installed` | yes |
| Symlink, or not a directory | `conflict` | no |
| Directory with no valid marker (missing, unreadable, wrong schema or name) | `conflict` | no |
| Marker valid, and `SKILL.md` sha256 ≠ marker sha256 | `locally-modified` | no |
| Marker valid, `SKILL.md` matches marker, marker sha256 = bundled sha256 | `unchanged` | no |
| Marker valid, `SKILL.md` matches marker, marker sha256 ≠ bundled sha256 | `updated` | yes |

When the skills root itself is unsafe (a symlinked root, or any path component that is a
symlink), the outcome is `conflict` and nothing is written. Any `OSError` during planning or
writing becomes `error` with a one-line reason. It never aborts the app install.

## Writes

- **Install:** create a temp dir `<root>/.counterfoil-work-session-XXXX` (mkdtemp, same
  filesystem). Write `SKILL.md` (0644) and the marker (0644), fsync both, then `os.rename`
  the temp dir to `<root>/counterfoil-work-session`. If the target appeared in the meantime,
  remove the temp dir and report `conflict`.
- **Update:** re-check the marker and digest just before writing. Rename the old directory
  to `<root>/.counterfoil-work-session-old-XXXX`, rename the staged directory into place, then
  remove the old one. A crash leaves either the old or the new directory at the target,
  plus at most one dot-prefixed leftover.
- **Leftovers:** a later run removes stale staging or old directories only when they carry
  a valid Counterfoil marker. Other dot-prefixed entries are left alone.

## Units

### `counterfoil_session/skill_install.py`

- `SkillTarget` (frozen): `provider`, `root: Path | None`, `reason: str | None`.
- `skill_targets(environ: Mapping[str, str] | None = None) -> tuple[SkillTarget, ...]`:
  resolves the table above, Claude first, then Codex.
- `SkillInstall` (frozen): `provider`, `path: str | None`, `outcome`, `sha256: str | None`
  (the bytes now in place, or `None`), `reason: str | None`. `to_json() -> dict`.
- `install_skill(skill: BuiltinSkill, targets: Iterable[SkillTarget]) ->
  tuple[SkillInstall, ...]`: plans and applies one target at a time. It never raises for a
  per-target problem.

### `counterfoil_session/install.py`

- `install(prefix, *, allow_dirty=False, skill_targets=None)`: when `skill_targets` is not
  `None`, the skill is installed after the app is renamed into place. The app's
  `install-receipt.json` is then rewritten atomically (temp file, fsync, `os.replace`) with
  `skill_installs: [...]`. When `skill_targets` is `None`, the receipt carries
  `skill_installs: null` ("not attempted"). Direct callers such as the existing tests
  therefore never touch provider directories.
- `main()` passes `skill_targets()` unless `--no-skills` is given. It prints one line per
  provider after the install line: `skill claude: installed ~/.claude/skills/counterfoil-work-session`.
  A `conflict` or `locally-modified` line adds: `left in place; remove it or rename it to let
  Counterfoil install its copy`.

## Error handling

- The app install succeeds or fails exactly as today. Skill outcomes never change its exit
  code.
- A permission error, full disk, or race becomes an `error` or `conflict` outcome with a
  reason, printed and recorded.
- The installer never follows a symlink when reading or writing. Reads use `O_NOFOLLOW`
  and `lstat` checks.

## Testing

New `session_tests/test_skill_install.py` (unittest style, synthetic homes via
`patch.object(Path, "home")` and explicit `environ` mappings):

- each outcome row, including `provider-absent` for a missing config dir and a relative env
  path;
- the installed `SKILL.md` bytes equal `builtin_skill.load("counterfoil-work-session").data`, and
  the marker sha256 equals the receipt sha256;
- the update path swaps atomically: simulate a crash after the old directory is renamed
  aside, and check that a rerun recovers to `updated` or `unchanged` with no user data lost;
- a symlinked target, a symlinked skills root, and a user skill without a marker are all
  left byte-for-byte untouched;
- `install()` without `skill_targets` writes `skill_installs: null` and touches no provider
  directory;
- `install()` with targets records outcomes in the receipt;
- `main()` with `sys.argv` patched to include `--no-skills` skips the step;
- existing `session_tests/test_install.py` passes unchanged.

## Docs

- `docs/guide/cli.md`, "Install and verify": the skill placement, the outcome table in
  short form, `--no-skills`, and the statement that placement is not activation.
- `AGENTS.md` architecture list: `skill_install.py` and its tests.
