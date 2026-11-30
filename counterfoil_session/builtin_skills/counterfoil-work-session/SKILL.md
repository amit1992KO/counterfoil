---
name: counterfoil-work-session
description: Coordinate a Counterfoil managed work session through its exact preview and apply services; use when starting or finishing a bounded work attempt.
metadata:
  version: "1"
---

# Counterfoil work session

Inspect the current saved-session status and selected project/Work first. Use `counterfoil session start PROJECT --work REF --json` to preview a new attempt and `counterfoil session finish ID --project PROJECT --json` to preview finish. For an internal project, include its exact `--project-id` on both commands. Report the displayed blockers, publication policy, digest, revision, and retained checkout honestly.

Only call an `--apply` command with the preview's exact digest, revision where required, and a stable retry key. Obtain operator authorization before applying or publishing if the current request has not already granted it. An explicit authorized request needs no second ceremony. Use `counterfoil session recover ID --finish` for an interrupted finish and `counterfoil session cleanup ID` only for its separate, digest-pinned temporary-candidate cleanup.

Do not merge, push, reset, remove worktrees, or clean branches directly. The shared service owns those mechanics and their proof. Provider exit, a successful check, and supplying this skill are not evidence that the work session finished; only the exact finished receipt is. Never claim the provider loaded or followed this skill unless the provider itself confirms that.
