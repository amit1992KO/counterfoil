"""Install a standalone application copy and executable into a user prefix."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from . import __version__, skill_install
from .builtin_skill import load as load_builtin_skill

MARKER = "# Astra session shell installer v1"
RECEIPT_FORMAT = 2


def _git(source: Path, *arguments: str) -> str | None:
    executable = shutil.which("git")
    if not executable:
        return None
    try:
        completed = subprocess.run(
            [executable, "-C", str(source), *arguments],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout if completed.returncode == 0 else None


def source_revision(source: Path) -> dict:
    """Name the exact source this build came from, or say it is unversioned.

    An installed copy is only as trustworthy as the tree it was tested on, so the
    receipt records the revision and whether that tree had uncommitted changes.
    An untracked tarball is 'unversioned', not 'clean' — absence of a VCS is not
    evidence of a match.
    """
    root = _git(source, "rev-parse", "--show-toplevel")
    if root is None:
        return {
            "vcs": None,
            "revision": None,
            "branch": None,
            "status": "unversioned",
            "changed_paths": [],
            "reason": "Source is not a readable git checkout; its revision is unknown",
        }
    revision = (_git(source, "rev-parse", "HEAD") or "").strip() or None
    branch = (_git(source, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
    porcelain = _git(source, "status", "--porcelain")
    if porcelain is None:
        return {
            "vcs": "git",
            "revision": revision,
            "branch": branch,
            "status": "unversioned",
            "changed_paths": [],
            "reason": "Working-tree status could not be read; cleanliness is unproven",
        }
    changed = [line for line in porcelain.splitlines() if line.strip()]
    return {
        "vcs": "git",
        "revision": revision,
        "branch": branch,
        "root": root.strip(),
        "status": "dirty" if changed else "clean",
        "changed_paths": sorted(line[3:] for line in changed)[:20],
        "changed_count": len(changed),
    }


def _record_skill_installs(receipt_path: Path, installs: list[dict]) -> None:
    """Rewrite the app receipt atomically with each provider's skill outcome."""
    receipt = json.loads(receipt_path.read_text())
    receipt["skill_installs"] = installs
    fd, temporary = tempfile.mkstemp(prefix=".receipt-", dir=receipt_path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(receipt, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, receipt_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def install(
    prefix: Path,
    *,
    allow_dirty: bool = False,
    skill_targets: Iterable[skill_install.SkillTarget] | None = None,
) -> Path:
    prefix = prefix.expanduser().resolve()
    source = Path(__file__).parent
    destination = prefix / "share" / "astra" / "app"
    binary = prefix / "bin" / "astra"
    if binary.exists() and MARKER not in binary.read_text(errors="replace")[:300]:
        raise ValueError(
            f"An unrelated executable already exists at {binary}; it was not replaced"
        )
    if destination.exists() and not (destination / "install-receipt.json").exists():
        raise ValueError(f"Unmanaged directory exists at {destination}; it was not replaced")
    # Preserving what the user already has comes first; only then is the source
    # itself judged, so a refusal here is never what destroyed an existing copy.
    revision = source_revision(source)
    if revision["status"] == "dirty" and not allow_dirty:
        listed = ", ".join(revision["changed_paths"][:5])
        raise ValueError(
            f"Source tree has {revision['changed_count']} uncommitted change(s) "
            f"({listed}); commit them, or install with --allow-dirty so the receipt "
            "records that this build has no reproducible source revision"
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix="install-", dir=destination.parent))
    backup = destination.with_name("previous")
    try:
        shutil.copytree(
            source,
            staged / "astra_session",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "INTERFACE.md"),
        )
        (staged / "install-receipt.json").write_text(
            json.dumps(
                {
                    "version": __version__,
                    "python": sys.executable,
                    "source": str(source),
                    "format": RECEIPT_FORMAT,
                    "installed_at": datetime.now(UTC).isoformat(),
                    "source_vcs": revision["vcs"],
                    "source_revision": revision["revision"],
                    "source_branch": revision["branch"],
                    "source_status": revision["status"],
                    "source_changed_paths": revision["changed_paths"],
                    "installed_from_dirty_tree": revision["status"] == "dirty",
                    "builtin_skill": load_builtin_skill("astra-work-session").metadata(),
                    "skill_installs": None,
                },
                indent=2,
            )
        )
        if backup.exists():
            if not (backup / "install-receipt.json").exists():
                raise ValueError("Unmanaged previous directory exists; refusing to remove it")
            shutil.rmtree(backup)
        if destination.exists():
            destination.rename(backup)
        staged.rename(destination)
        shim = (
            "#!/bin/sh\n"
            + MARKER
            + "\nexec "
            + shlex.quote(sys.executable)
            + " "
            + shlex.quote(str(destination / "astra_session" / "run.py"))
            + ' "$@"\n'
        )
        fd, path = tempfile.mkstemp(prefix=".astra-", dir=binary.parent)
        with os.fdopen(fd, "w") as output:
            output.write(shim)
        os.chmod(path, 0o755)
        os.replace(path, binary)
        if skill_targets is not None:
            results = skill_install.install_skill(
                load_builtin_skill("astra-work-session"), skill_targets
            )
            _record_skill_installs(
                destination / "install-receipt.json", [r.to_json() for r in results]
            )
        return binary
    finally:
        if staged.exists():
            shutil.rmtree(staged)


def main() -> None:
    parser = argparse.ArgumentParser(description="Install the independent Astra application")
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local")
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Install from a source tree with uncommitted changes, recorded in the receipt",
    )
    parser.add_argument(
        "--no-skills",
        action="store_true",
        help="Do not place the astra-work-session skill in provider skills directories",
    )
    args = parser.parse_args()
    try:
        binary = install(
            args.prefix,
            allow_dirty=args.allow_dirty,
            skill_targets=None if args.no_skills else skill_install.skill_targets(),
        )
        print(f"Installed Astra {__version__}: {binary}")
        receipt_path = (
            args.prefix.expanduser().resolve() / "share/astra/app/install-receipt.json"
        )
        for line in skill_install.summary_lines(
            json.loads(receipt_path.read_text()).get("skill_installs")
        ):
            print(line)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Astra install: {exc}\n")


if __name__ == "__main__":
    main()
