"""Declarative ownership boundaries for installed native provider surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

CapabilityStatus = Literal["native", "counterfoil", "unsupported"]
CapabilityOwner = Literal["provider", "counterfoil", "none"]
CapabilityDecision = Literal["delegate", "build", "fallback"]

_OBSERVED_AT = "2026-09-22"
_CODEX_DOCS = "https://developers.openai.com/codex/app-server"
_CODEX_SUBAGENT_DOCS = "https://developers.openai.com/codex/subagents"
_CODEX_INSTRUCTION_DOCS = "https://developers.openai.com/codex/agent-configuration/agents-md"
_CLAUDE_DOCS = "https://docs.anthropic.com/en/docs/claude-code/cli-reference"
_CLAUDE_CHECKPOINT_DOCS = "https://code.claude.com/docs/en/checkpointing"
_GEMINI_DOCS = "https://geminicli.com/docs/"
_DESIGN_PROOF = (
    "docs/superpowers/specs/"
    "2026-09-21-evergreen-entity-runtimes-design.md#provider-native-ownership"
)
_CODEX_PROBE = "session_tests/fixtures/providers/codex-0.155.1.json"
_CLAUDE_PROBE = "session_tests/fixtures/providers/claude-2.1.257.json"
_GEMINI_PROBE = "session_tests/fixtures/providers/gemini-unavailable.json"
_COUNTERFOIL_OWNERSHIP_PROBE = (
    "python3 -m unittest "
    "session_tests.test_provider_capabilities.ProviderCapabilitiesTests."
    "test_only_declared_counterfoil_fields_can_be_built -v"
)


@dataclass(frozen=True)
class CapabilityProof:
    """Official and installed-surface evidence for one capability decision."""

    official_source: str | None
    local_probe: str | None
    observed_at: str


@dataclass(frozen=True)
class CapabilityBoundary:
    """One build, delegate, or truthful-fallback decision."""

    status: CapabilityStatus
    owner: CapabilityOwner
    decision: CapabilityDecision
    transport: str | None
    proof: CapabilityProof
    verified: bool


@dataclass(frozen=True)
class ProviderCapabilities:
    """Version-pinned provider and Counterfoil ownership declarations."""

    provider: str
    version: str
    session_identity: CapabilityBoundary
    continuation: CapabilityBoundary
    history: CapabilityBoundary
    streaming_events: CapabilityBoundary
    approvals: CapabilityBoundary
    authentication: CapabilityBoundary
    tools: CapabilityBoundary
    subagents: CapabilityBoundary
    compaction_checkpoints: CapabilityBoundary
    headless_transport: CapabilityBoundary
    instruction_configuration_discovery: CapabilityBoundary
    cross_runtime_context_isolation: CapabilityBoundary
    project_replica_runtime_identity: CapabilityBoundary
    scoped_projection: CapabilityBoundary
    record_message_continuity: CapabilityBoundary
    invocation_attribution: CapabilityBoundary
    cross_provider_normalization: CapabilityBoundary
    receipts: CapabilityBoundary


def _native(
    transport: str,
    official_source: str,
    local_probe: str,
) -> CapabilityBoundary:
    return CapabilityBoundary(
        status="native",
        owner="provider",
        decision="delegate",
        transport=transport,
        proof=CapabilityProof(official_source, local_probe, _OBSERVED_AT),
        verified=True,
    )


def _counterfoil(transport: str) -> CapabilityBoundary:
    return CapabilityBoundary(
        status="counterfoil",
        owner="counterfoil",
        decision="build",
        transport=transport,
        proof=CapabilityProof(_DESIGN_PROOF, _COUNTERFOIL_OWNERSHIP_PROBE, _OBSERVED_AT),
        verified=True,
    )


def _unsupported(
    *,
    owner: CapabilityOwner,
    official_source: str | None,
    local_probe: str | None,
) -> CapabilityBoundary:
    return CapabilityBoundary(
        status="unsupported",
        owner=owner,
        decision="fallback",
        transport=None,
        proof=CapabilityProof(official_source, local_probe, _OBSERVED_AT),
        verified=False,
    )


_COUNTERFOIL_BOUNDARIES = MappingProxyType(
    {
        "project_replica_runtime_identity": _counterfoil("counterfoil-runtime-registry"),
        "scoped_projection": _counterfoil("counterfoil-launch-projection"),
        "record_message_continuity": _counterfoil("counterfoil-runtime-store"),
        "invocation_attribution": _counterfoil("counterfoil-invocation-receipt"),
        "cross_provider_normalization": _counterfoil("counterfoil-event-view"),
        "receipts": _counterfoil("counterfoil-receipt-store"),
    }
)


def _codex() -> ProviderCapabilities:
    def app_server() -> CapabilityBoundary:
        return _native("app-server", _CODEX_DOCS, _CODEX_PROBE)

    return ProviderCapabilities(
        provider="codex",
        version="0.155.1",
        session_identity=app_server(),
        continuation=app_server(),
        history=app_server(),
        streaming_events=app_server(),
        approvals=app_server(),
        authentication=app_server(),
        tools=app_server(),
        subagents=_native("app-server", _CODEX_SUBAGENT_DOCS, _CODEX_PROBE),
        compaction_checkpoints=app_server(),
        headless_transport=app_server(),
        instruction_configuration_discovery=_unsupported(
            owner="provider",
            official_source=_CODEX_INSTRUCTION_DOCS,
            local_probe=_CODEX_PROBE,
        ),
        cross_runtime_context_isolation=_unsupported(
            owner="provider",
            official_source=_CODEX_DOCS,
            local_probe=_CODEX_PROBE,
        ),
        **_COUNTERFOIL_BOUNDARIES,
    )


def _claude() -> ProviderCapabilities:
    def cli() -> CapabilityBoundary:
        return _native("claude-cli", _CLAUDE_DOCS, _CLAUDE_PROBE)

    return ProviderCapabilities(
        provider="claude",
        version="2.1.257",
        session_identity=cli(),
        continuation=cli(),
        history=cli(),
        streaming_events=_native("stream-json", _CLAUDE_DOCS, _CLAUDE_PROBE),
        approvals=_native("permission-mode", _CLAUDE_DOCS, _CLAUDE_PROBE),
        authentication=cli(),
        tools=cli(),
        subagents=cli(),
        compaction_checkpoints=_native(
            "claude-session",
            _CLAUDE_CHECKPOINT_DOCS,
            _CLAUDE_PROBE,
        ),
        headless_transport=_native("claude-print", _CLAUDE_DOCS, _CLAUDE_PROBE),
        instruction_configuration_discovery=_native(
            "claude-cli-discovery",
            _CLAUDE_DOCS,
            _CLAUDE_PROBE,
        ),
        cross_runtime_context_isolation=_unsupported(
            owner="provider",
            official_source=_CLAUDE_DOCS,
            local_probe=_CLAUDE_PROBE,
        ),
        **_COUNTERFOIL_BOUNDARIES,
    )


def _unsupported_manifest(
    provider: str,
    version: str,
    *,
    official_source: str | None,
    local_probe: str | None,
) -> ProviderCapabilities:
    owner: CapabilityOwner = "provider" if official_source else "none"
    unsupported = {
        field: _unsupported(
            owner=owner,
            official_source=official_source,
            local_probe=local_probe,
        )
        for field in (
            "session_identity",
            "continuation",
            "history",
            "streaming_events",
            "approvals",
            "authentication",
            "tools",
            "subagents",
            "compaction_checkpoints",
            "headless_transport",
            "instruction_configuration_discovery",
            "cross_runtime_context_isolation",
        )
    }
    return ProviderCapabilities(
        provider=provider,
        version=version,
        **unsupported,
        **_COUNTERFOIL_BOUNDARIES,
    )


_CAPABILITIES = MappingProxyType(
    {
        ("codex", "0.155.1"): _codex(),
        ("claude", "2.1.257"): _claude(),
        ("gemini", "uninstalled"): _unsupported_manifest(
            "gemini",
            "uninstalled",
            official_source=_GEMINI_DOCS,
            local_probe=_GEMINI_PROBE,
        ),
    }
)
_KNOWN_PROVIDERS = MappingProxyType(
    {
        "codex": (_CODEX_DOCS, None),
        "claude": (_CLAUDE_DOCS, None),
        "gemini": (_GEMINI_DOCS, _GEMINI_PROBE),
    }
)


def capabilities_for(provider: str, version: str) -> ProviderCapabilities:
    """Return an exact manifest or a non-emulating unsupported fallback."""
    normalized = provider.strip().casefold()
    manifest = _CAPABILITIES.get((normalized, version))
    if manifest is not None:
        return manifest
    official_source, local_probe = _KNOWN_PROVIDERS.get(normalized, (None, None))
    return _unsupported_manifest(
        normalized or provider,
        version,
        official_source=official_source,
        local_probe=local_probe,
    )
