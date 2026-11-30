"""Exact-byte metadata for packaged Counterfoil coordination skills."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BuiltinSkill:
    name: str
    version: str
    data: bytes
    sha256: str

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "strict")

    def metadata(self) -> dict[str, str | int]:
        return {
            "name": self.name,
            "version": self.version,
            "sha256": self.sha256,
            "utf8_bytes": len(self.data),
        }


def load(name: str) -> BuiltinSkill:
    """Load only the canonical packaged skill, without provider-discovery claims."""
    if name != "counterfoil-work-session":
        raise ValueError("Unknown Counterfoil built-in skill")
    path = Path(__file__).parent / "builtin_skills" / name / "SKILL.md"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 16_000:
            raise ValueError("Built-in skill is not a bounded regular file")
        data = os.read(fd, 16_001)
        if len(data) != metadata.st_size:
            raise ValueError("Built-in skill changed while reading")
    finally:
        os.close(fd)
    data.decode("utf-8", "strict")
    return BuiltinSkill(name, "1", data, hashlib.sha256(data).hexdigest())
