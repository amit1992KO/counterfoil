"""The suite never inherits the developer's live Astra session or state directory.

ASTRA_SESSION_ID is exported into every Astra-launched worker, so a suite run from
inside an Astra session would otherwise resolve fixtures against that real session.
A test that exercises the environment binding sets the variable itself.
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _isolated_astra_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ASTRA_SESSION_ID", "ASTRA_STATE_DIR", "ASTRA_METHOD_REVISION"):
        monkeypatch.delenv(name, raising=False)
    assert "ASTRA_SESSION_ID" not in os.environ
