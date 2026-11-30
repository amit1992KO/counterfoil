"""Provider-native capability ownership and fallback boundaries."""

from __future__ import annotations

import json
import unittest
from dataclasses import FrozenInstanceError, fields
from pathlib import Path

from counterfoil_session.provider_capabilities import capabilities_for

PROVIDER_NATIVE_FIELDS = (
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
)
PROVIDER_BOUNDARY_FIELDS = PROVIDER_NATIVE_FIELDS + (
    "instruction_configuration_discovery",
    "cross_runtime_context_isolation",
)
COUNTERFOIL_OWNED_FIELDS = (
    "project_replica_runtime_identity",
    "scoped_projection",
    "record_message_continuity",
    "invocation_attribution",
    "cross_provider_normalization",
    "receipts",
)
FIXTURES = Path(__file__).parent / "fixtures/providers"


class ProviderCapabilitiesTests(unittest.TestCase):
    def test_codex_delegates_approvals_and_history(self) -> None:
        caps = capabilities_for("codex", "0.155.1")

        self.assertEqual(caps.approvals.owner, "provider")
        self.assertEqual(caps.history.transport, "app-server")
        self.assertFalse(caps.cross_runtime_context_isolation.verified)

    def test_native_capabilities_name_transport_and_dual_proof(self) -> None:
        for provider, version in (("codex", "0.155.1"), ("claude", "2.1.257")):
            with self.subTest(provider=provider):
                caps = capabilities_for(provider, version)
                for field in PROVIDER_NATIVE_FIELDS:
                    capability = getattr(caps, field)
                    self.assertEqual(capability.status, "native", field)
                    self.assertEqual(capability.owner, "provider", field)
                    self.assertEqual(capability.decision, "delegate", field)
                    self.assertTrue(capability.transport, field)
                    self.assertTrue(capability.proof.official_source, field)
                    self.assertTrue(capability.proof.local_probe, field)
                    self.assertTrue(capability.verified, field)

    def test_instruction_configuration_discovery_is_provider_specific(self) -> None:
        codex = capabilities_for("codex", "0.155.1")
        claude = capabilities_for("claude", "2.1.257")
        gemini = capabilities_for("gemini", "uninstalled")

        self.assertTrue(hasattr(codex, "instruction_configuration_discovery"))
        self.assertTrue(hasattr(claude, "instruction_configuration_discovery"))
        self.assertTrue(hasattr(gemini, "instruction_configuration_discovery"))
        self.assertEqual(
            (
                codex.instruction_configuration_discovery.status,
                codex.instruction_configuration_discovery.owner,
                codex.instruction_configuration_discovery.decision,
                codex.instruction_configuration_discovery.transport,
                codex.instruction_configuration_discovery.proof.official_source,
                codex.instruction_configuration_discovery.proof.local_probe,
                codex.instruction_configuration_discovery.verified,
            ),
            (
                "unsupported",
                "provider",
                "fallback",
                None,
                "https://developers.openai.com/codex/agent-configuration/agents-md",
                "session_tests/fixtures/providers/codex-0.155.1.json",
                False,
            ),
        )
        self.assertEqual(
            (
                claude.instruction_configuration_discovery.status,
                claude.instruction_configuration_discovery.owner,
                claude.instruction_configuration_discovery.decision,
                claude.instruction_configuration_discovery.transport,
                claude.instruction_configuration_discovery.proof.official_source,
                claude.instruction_configuration_discovery.proof.local_probe,
                claude.instruction_configuration_discovery.verified,
            ),
            (
                "native",
                "provider",
                "delegate",
                "claude-cli-discovery",
                "https://docs.anthropic.com/en/docs/claude-code/cli-reference",
                "session_tests/fixtures/providers/claude-2.1.257.json",
                True,
            ),
        )
        self.assertEqual(
            (
                gemini.instruction_configuration_discovery.status,
                gemini.instruction_configuration_discovery.owner,
                gemini.instruction_configuration_discovery.decision,
                gemini.instruction_configuration_discovery.transport,
                gemini.instruction_configuration_discovery.proof.official_source,
                gemini.instruction_configuration_discovery.proof.local_probe,
                gemini.instruction_configuration_discovery.verified,
            ),
            (
                "unsupported",
                "provider",
                "fallback",
                None,
                "https://geminicli.com/docs/",
                "session_tests/fixtures/providers/gemini-unavailable.json",
                False,
            ),
        )

    def test_every_baseline_decision_has_appropriate_evidence(self) -> None:
        capability_fields = {
            field.name for field in fields(capabilities_for("codex", "0.155.1"))
        } - {"provider", "version"}
        self.assertEqual(
            capability_fields,
            set(PROVIDER_BOUNDARY_FIELDS + COUNTERFOIL_OWNED_FIELDS),
        )
        provider_probes = {
            "codex": "session_tests/fixtures/providers/codex-0.155.1.json",
            "claude": "session_tests/fixtures/providers/claude-2.1.257.json",
            "gemini": "session_tests/fixtures/providers/gemini-unavailable.json",
        }
        for provider, version in (
            ("codex", "0.155.1"),
            ("claude", "2.1.257"),
            ("gemini", "uninstalled"),
        ):
            caps = capabilities_for(provider, version)
            for field in PROVIDER_BOUNDARY_FIELDS + COUNTERFOIL_OWNED_FIELDS:
                with self.subTest(provider=provider, field=field):
                    capability = getattr(caps, field)
                    self.assertTrue(capability.proof.official_source)
                    self.assertTrue(capability.proof.local_probe)
                    if capability.decision == "build":
                        self.assertEqual(capability.status, "counterfoil")
                        self.assertEqual(capability.owner, "counterfoil")
                        self.assertTrue(capability.transport)
                        self.assertTrue(capability.verified)
                        self.assertEqual(
                            capability.proof.official_source,
                            "docs/superpowers/specs/"
                            "2026-09-21-evergreen-entity-runtimes-design.md"
                            "#provider-native-ownership",
                        )
                        self.assertIn(
                            "test_only_declared_counterfoil_fields_can_be_built",
                            capability.proof.local_probe,
                        )
                    elif capability.decision == "delegate":
                        self.assertEqual(capability.status, "native")
                        self.assertEqual(capability.owner, "provider")
                        self.assertTrue(capability.transport)
                        self.assertTrue(capability.verified)
                        self.assertTrue(capability.proof.official_source.startswith("https://"))
                        self.assertEqual(
                            capability.proof.local_probe,
                            provider_probes[provider],
                        )
                    else:
                        self.assertEqual(capability.decision, "fallback")
                        self.assertEqual(capability.status, "unsupported")
                        self.assertIsNone(capability.transport)
                        self.assertFalse(capability.verified)
                        self.assertTrue(capability.proof.official_source.startswith("https://"))
                        self.assertEqual(
                            capability.proof.local_probe,
                            provider_probes[provider],
                        )

    def test_only_declared_counterfoil_fields_can_be_built(self) -> None:
        caps = capabilities_for("codex", "0.155.1")
        for field in COUNTERFOIL_OWNED_FIELDS:
            capability = getattr(caps, field)
            self.assertEqual(capability.status, "counterfoil")
            self.assertEqual(capability.owner, "counterfoil")
            self.assertEqual(
                capability.proof.local_probe,
                "python3 -m unittest "
                "session_tests.test_provider_capabilities.ProviderCapabilitiesTests."
                "test_only_declared_counterfoil_fields_can_be_built -v",
            )
        built = {
            field
            for field in PROVIDER_BOUNDARY_FIELDS + COUNTERFOIL_OWNED_FIELDS
            if getattr(caps, field).decision == "build"
        }

        self.assertEqual(built, set(COUNTERFOIL_OWNED_FIELDS))

    def test_unprobed_gemini_capabilities_remain_unsupported(self) -> None:
        caps = capabilities_for("gemini", "uninstalled")

        for field in PROVIDER_BOUNDARY_FIELDS:
            capability = getattr(caps, field)
            self.assertEqual(capability.status, "unsupported", field)
            self.assertEqual(capability.owner, "provider", field)
            self.assertEqual(capability.decision, "fallback", field)
            self.assertIsNone(capability.transport, field)
            self.assertFalse(capability.verified, field)
        self.assertFalse(caps.cross_runtime_context_isolation.verified)

    def test_unknown_provider_or_version_never_enables_native_behavior(self) -> None:
        for provider, version in (("codex", "9.9.9"), ("other", "1.0")):
            with self.subTest(provider=provider, version=version):
                caps = capabilities_for(provider, version)
                for field in PROVIDER_BOUNDARY_FIELDS:
                    capability = getattr(caps, field)
                    self.assertEqual(capability.status, "unsupported", field)
                    self.assertEqual(capability.decision, "fallback", field)
                    self.assertFalse(capability.verified, field)

    def test_capability_values_are_immutable(self) -> None:
        caps = capabilities_for("codex", "0.155.1")

        with self.assertRaises(FrozenInstanceError):
            caps.version = "changed"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            caps.approvals.owner = "counterfoil"  # type: ignore[misc]

    def test_bounded_fixtures_pin_installed_surface_witnesses(self) -> None:
        codex = json.loads((FIXTURES / "codex-0.155.1.json").read_text())
        claude = json.loads((FIXTURES / "claude-2.1.257.json").read_text())
        gemini = json.loads((FIXTURES / "gemini-unavailable.json").read_text())

        self.assertEqual(codex["version_output"], "codex-cli 0.155.1")
        self.assertEqual(codex["schema"]["bytes"], 697192)
        self.assertEqual(
            codex["schema"]["sha256"],
            "f1f3591667d8dcf77352c04be5d0667153e492d1a378e4205d69e9af6f31c0c3",
        )
        self.assertEqual(
            set(codex["schema"]["method_witnesses"]),
            {
                "account/login/start",
                "account/read",
                "app/installed",
                "command/exec",
                "item/commandExecution/requestApproval",
                "item/completed",
                "item/started",
                "item/tool/call",
                "skills/list",
                "thread/compact/start",
                "thread/items/list",
                "thread/resume",
                "thread/revert",
                "thread/rollback",
                "thread/start",
                "thread/turns/list",
                "turn/completed",
                "turn/start",
            },
        )
        self.assertEqual(
            set(codex["schema"]["type_witnesses"]),
            {"CollabAgentToolCallThreadItem", "SubAgentActivityThreadItem"},
        )
        self.assertEqual(claude["version_output"], "2.1.257 (Claude Code)")
        self.assertEqual(
            set(claude["help_witnesses"]),
            {
                "--setting-sources",
                "--agents",
                "--autocompact",
                "--background",
                "--continue",
                "--input-format=stream-json",
                "--output-format=stream-json",
                "--permission-mode",
                "--resume",
                "--session-id",
                "--tools",
                "CLAUDE.md auto-discovery",
                "auth",
            },
        )
        self.assertIn("--setting-sources", claude["help_witnesses"])
        self.assertIn("CLAUDE.md auto-discovery", claude["help_witnesses"])
        self.assertEqual(
            codex["instruction_configuration_discovery"],
            {"probe": "not-run", "support": "unsupported", "verified": False},
        )
        self.assertEqual(
            claude["instruction_configuration_discovery"],
            {
                "help_witnesses": [
                    "--setting-sources",
                    "CLAUDE.md auto-discovery",
                ],
                "probe": "claude --help",
                "support": "native",
                "transport": "claude-cli-discovery",
                "verified": True,
            },
        )
        self.assertEqual(
            gemini["instruction_configuration_discovery"],
            {"probe": "unavailable", "support": "unsupported", "verified": False},
        )
        self.assertFalse(codex["cross_runtime_context_isolation"]["verified"])
        self.assertFalse(claude["cross_runtime_context_isolation"]["verified"])
        self.assertFalse(gemini["executable_found"])
        self.assertFalse(gemini["cross_runtime_context_isolation"]["verified"])
        self.assertEqual(gemini["support"], "unsupported")


if __name__ == "__main__":
    unittest.main()
