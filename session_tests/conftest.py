"""The suite never inherits the developer's live Counterfoil session or state directory.

COUNTERFOIL_SESSION_ID is exported into every Counterfoil-launched worker, so a suite run from
inside a Counterfoil session would otherwise resolve fixtures against that real session.
A test that exercises the environment binding sets the variable itself.
CLAUDE_CODE_SESSION_ID and CLAUDE_CONFIG_DIR are removed for the same reason, because a
suite run from inside Claude Code would otherwise bind to the live session.

The suite also never resolves the developer's real provider CLIs. Launch code looks the
provider up on PATH before a test's patched spawn runs, so inert `claude` and `codex` stand-ins
are placed first on PATH. A machine with neither installed, such as CI, then runs the same
suite, and no test can start a real provider by accident.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_counterfoil_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    for name in (
        "COUNTERFOIL_SESSION_ID",
        "COUNTERFOIL_STATE_DIR",
        "COUNTERFOIL_METHOD_REVISION",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CONFIG_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    # The fingerprint key is per user; the suite must never create or read the real one.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("xdg-state")))
    assert "COUNTERFOIL_SESSION_ID" not in os.environ


@pytest.fixture(scope="session")
def _inert_provider_directory(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("inert-providers")
    for name in ("claude", "codex"):
        stand_in = folder / name
        stand_in.write_text("#!/bin/sh\nexit 0\n")
        stand_in.chmod(0o755)
    return folder


@pytest.fixture(autouse=True)
def _inert_providers_on_path(
    monkeypatch: pytest.MonkeyPatch, _inert_provider_directory: Path
) -> None:
    monkeypatch.setenv(
        "PATH", f"{_inert_provider_directory}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
    )
