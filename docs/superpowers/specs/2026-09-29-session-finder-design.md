# Session finder and repository fingerprint — design

Status: approved 2026-09-29. Build 1 of 3 adopted from a review of an existing session CLI
(internal analysis, not published). Builds 2
(skill installer) and 3 (resumable doctor) get their own specs.

## Problem

`counterfoil discover` (`counterfoil_session/observer.py:179`) knows two providers, returns bare
`{provider, path}` rows, and matches Claude logs by the lossy folder encoding, so
`Headless counterfoil 6` and `Headless-counterfoil-6` collide. `counterfoil worker register` requires the
operator to supply a provider session ID by hand. That review showed a better pattern:
a data-driven source registry, per-session working-directory attribution with explicit
confidence, and a repository fingerprint that recognizes other checkouts of one repo.

## Goals

1. Find native provider sessions that belong to a Counterfoil project, with a stated
   confidence for each match, without reading message bodies.
2. Let an external worker bind itself (`--self`) without a hand-typed session ID, and
   refuse rather than guess when identity is ambiguous.
3. Recognize worktrees and other clones of the same repository without publishing a
   dictionary-reversible repository hash.

## Non-goals

- No stored catalog: the catalog is rebuilt on every call (operator decision).
- No provider beyond Claude and Codex in this build; the registry makes adding one a
  single entry.
- No upload, sync, fork, or write into any provider store.
- No first-prompt titles.
- Using the fingerprint to locate a checkout on resume or import is a follow-up.

## Units

### `counterfoil_session/repo_fingerprint.py`

- `normalize_remote(url: str) -> str | None`: lowercase host; strip scheme, user info,
  port, trailing `/` and `.git`; convert scp form `git@host:owner/repo` to
  `host/owner/repo`; keep path case-insensitive for `github.com`, `gitlab.com` and
  `bitbucket.org` hosts only. Returns `None` for local paths and unparseable input.
- `fingerprint_key(state_dir: Path) -> bytes`: reads or creates `fingerprint.key`
  (32 random bytes) in Counterfoil's private state directory; directory 0700, file 0600,
  created atomically (temp file + fsync + rename). The key is per user and machine so
  two clones on one machine match; refuses a symlinked or group/world-readable key.
- `repository_fingerprint(checkout: Path, key: bytes) -> RepositoryFingerprint | None`:
  runs `git rev-parse --show-toplevel`, `--git-common-dir`, and
  `git config --get remote.origin.url` through the existing `git_command` helper.
  Returns frozen `RepositoryFingerprint(fingerprint, toplevel, common_dir,
  relative_cwd)` where `fingerprint = "rfp1:" + HMAC-SHA256(key, normalized)[:32 hex]`;
  `fingerprint` is `None` when there is no usable remote.

### `counterfoil_session/native_sessions.py`

- `SessionSource` (frozen): `provider`, `roots: Callable[[], tuple[Path, ...]]`,
  `file_glob`, `verification` (`documented` | `observed`).
  - claude: `$CLAUDE_CONFIG_DIR/projects` else `~/.claude/projects`, `*/*.jsonl`.
  - codex: `$CODEX_HOME/sessions` and `~/.codex/sessions` (deduplicated by resolved
    path; relative `CODEX_HOME` resolves from the project, matching today's behavior),
    `YYYY/MM/DD/rollout-*.jsonl`.
- `NativeSession` (frozen): `provider`, `session_id`, `path`, `cwd`, `cwd_evidence`,
  `confidence`, `match`, `title`, `title_source`, `updated_at`, `size_bytes`,
  `git_branch`, `workspace` (`RepositoryFingerprint` fields or `None`).
- `find_sessions(project, *, providers=None, since=None, include_unresolved=False,
  state_dir) -> FindResult` where `FindResult` (frozen) holds `sessions` (newest first)
  and `omissions` counts: `unreadable`, `capped`, `unsafe`, `unresolved`.

Confidence rules (first match wins):

| Confidence | Rule | `match` |
|---|---|---|
| `authoritative` | a `cwd` recorded in the log resolves to the project or a descendant | `exact` |
| `corroborated` | the recorded `cwd` is a checkout sharing the project's git common dir, or whose repository fingerprint equals the project's | `worktree` or `same-remote` |
| `heuristic` | no `cwd` found in the bounded read, but the Claude folder name equals the project's encoding | `folder-name` |
| `unresolved` | none of the above; reported only with `include_unresolved` | `none` |

Reads (never message bodies):

- Newest 300 files per provider by mtime; the rest count as `capped`.
- Head read of 64 KiB: Claude takes `sessionId`, `cwd`, `gitBranch` from the first
  lines that carry them; Codex takes `payload.id` and `payload.cwd` from the
  `session_meta` first line.
- Tail read of 256 KiB for the newest title line: `custom-title` beats `ai-title`
  (Claude). Titles are truncated to 120 characters and passed through the existing
  observer redaction (`_safe_text`).
- Paths rejected by the existing `_safe_path` (symlinks, secret-looking segments) count
  as `unsafe`; read errors count as `unreadable`.
- Only JSON lines are parsed; a malformed line is skipped, not fatal.

### Compatibility

`observer.discover_sources(project)` keeps its signature and `[{provider, path}]` return
shape and cap of 10, now built from `find_sessions` with authoritative and corroborated
rows only. `assessment_sources.py` is unchanged.

## CLI

`counterfoil discover [project] [--json] [--all] [--provider claude|codex] [--since 7d]`

- Human output: one row per session — agent, short ID, updated time, confidence, title —
  then an omissions line. The existing line "Discovery is project matching; it does not
  prove worker identity." stays.
- JSON: `{"sessions": [...], "omissions": {...}}`; each session keeps `provider` and
  `path` keys.

`counterfoil worker register --self` (mutually exclusive with `--provider-session-id`):

1. `CLAUDE_CODE_SESSION_ID` is set: provider `claude`, `identity_source:
   "provider-environment"`.
2. Else exactly one `authoritative` session updated within the last 10 minutes:
   `identity_source: "unique-recent-session"`.
3. Else refuse with exit code 2, listing candidates (provider, ID, updated, confidence)
   and the explicit `--provider-session-id` command to run.

All existing checks in `register_external_worker` still apply. The receipt adds
`identity_source`, `match_confidence`, and `workspace {fingerprint, relative_cwd}`
(`null` when not a git checkout).

## Error handling

- Nothing in discovery raises for a single bad file; failures become omission counts.
- A missing provider root is not an error.
- Fingerprint failures (no git, no remote, key unreadable) yield `workspace: null` and
  fall back to the other rules; a key with unsafe permissions is refused with a message
  naming the path.
- `--self` never binds a `heuristic` or `corroborated` session.

## Testing

New `session_tests/test_native_sessions.py` and `session_tests/test_repo_fingerprint.py`
(unittest, synthetic home directories, `patch.object(Path, "home")`, env patches):

- each confidence level, including a real `git worktree` for `corroborated/worktree`
  and two clones with one remote for `same-remote`;
- the lossy-encoding collision (`a b` vs `a-b`) is not reported as authoritative;
- both Codex roots, deduplicated;
- symlinked log refused; a sentinel string in a message body never appears in output;
- the 300-file cap and omission counts;
- `custom-title` beats `ai-title`; title truncation and redaction;
- `--self` via environment, via unique recent session, and refusal when ambiguous;
- URL normalization table (scp, https, ssh://, user info, port, `.git`, case);
- key file created 0600, reused, refused when world-readable or symlinked;
- existing `test_observer.py` discovery tests pass unchanged.

## Docs

- `docs/COUNTERFOIL-SESSION.md`, "Workers started outside Counterfoil": `--self` and confidence.
- `AGENTS.md` architecture list: the two new modules and their tests.
