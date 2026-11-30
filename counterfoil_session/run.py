#!/usr/bin/env python3
"""Absolute-path entry point for installed shim and multiplexer child sessions."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from counterfoil_session.cli import main  # noqa: E402

raise SystemExit(main())
