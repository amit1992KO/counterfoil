"""Install a standalone application copy and executable into a user prefix."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from . import __version__

MARKER = "# Astra session shell installer v1"


def install(prefix: Path) -> Path:
    prefix = prefix.expanduser().resolve()
    destination = prefix / "share" / "astra" / "app"
    binary = prefix / "bin" / "astra"
    if binary.exists() and MARKER not in binary.read_text(errors="replace")[:300]:
        raise ValueError(
            f"An unrelated executable already exists at {binary}; it was not replaced"
        )
    if destination.exists() and not (destination / "install-receipt.json").exists():
        raise ValueError(f"Unmanaged directory exists at {destination}; it was not replaced")
    destination.parent.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix="install-", dir=destination.parent))
    backup = destination.with_name("previous")
    try:
        shutil.copytree(
            Path(__file__).parent,
            staged / "astra_session",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "INTERFACE.md"),
        )
        (staged / "install-receipt.json").write_text(
            json.dumps(
                {
                    "version": __version__,
                    "python": sys.executable,
                    "source": str(Path(__file__).parent),
                    "format": 1,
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
        return binary
    finally:
        if staged.exists():
            shutil.rmtree(staged)


def main() -> None:
    parser = argparse.ArgumentParser(description="Install the independent Astra application")
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local")
    args = parser.parse_args()
    try:
        print(f"Installed Astra {__version__}: {install(args.prefix)}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Astra install: {exc}\n")


if __name__ == "__main__":
    main()
