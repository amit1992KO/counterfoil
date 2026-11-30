"""Validated argument-vector adapters for Counterfoil provider launches."""

from __future__ import annotations

import re
from pathlib import Path

NATIVE_PROVIDERS = ("claude", "codex", "gemini")

_COMMON_REDIRECTION = {
    "--continue",
    "--cwd",
    "--directory",
    "--remote",
    "--remote-control",
    "--resume",
    "--session-id",
    "-r",
    "resume",
}

_BLOCKED_OPTIONS = {
    "claude": _COMMON_REDIRECTION
    | {
        "--add-dir",
        "--append-system-prompt",
        "--append-system-prompt-file",
        "--cloud",
        "--environment",
        "--from-pr",
        "--system-prompt",
        "--system-prompt-file",
        "--system-prompt-snapshot",
        "--teleport",
        "--worktree",
        "-c",
        "-w",
    },
    "codex": _COMMON_REDIRECTION
    | {
        "--add-dir",
        "--cd",
        "-C",
        "cloud",
        "fork",
        "remote-control",
    },
    "gemini": _COMMON_REDIRECTION
    | {
        "--",
        "--include-directories",
        "--prompt",
        "--prompt-interactive",
        "-i",
        "-p",
    },
}

_SHELL_EXECUTABLES = {
    "bash",
    "cmd",
    "cmd.exe",
    "dash",
    "fish",
    "ksh",
    "powershell",
    "powershell.exe",
    "pwsh",
    "sh",
    "zsh",
}

_INTERPRETER_EVAL_OPTIONS = {
    "node": {"-e", "--eval", "-p", "--print"},
    "nodejs": {"-e", "--eval", "-p", "--print"},
    "osascript": {"-e"},
    "perl": {"-e", "-E"},
    "php": {"-r"},
    "python": {"-c"},
    "python2": {"-c"},
    "python3": {"-c"},
    "ruby": {"-e"},
}


def provider_names(session: dict) -> list[str]:
    """Return native provider names followed by valid custom adapter names."""
    adapters = session.get("provider_adapters", {})
    if not isinstance(adapters, dict):
        return list(NATIVE_PROVIDERS)
    custom = sorted(
        name
        for name in adapters
        if isinstance(name, str) and name and name not in NATIVE_PROVIDERS
    )
    return [*NATIVE_PROVIDERS, *custom]


def _option_name(argument: str) -> str:
    option = argument.split("=", 1)[0]
    return option.lower() if option.startswith("--") else option


def _validate_native_options(provider: str, extra: list[str]) -> None:
    if not all(isinstance(argument, str) and argument for argument in extra):
        raise ValueError("Provider options must be non-empty argument strings")
    blocked = _BLOCKED_OPTIONS[provider]
    compact_prefixes = {
        "claude": ("-c", "-r", "-w"),
        "codex": ("-C", "-r"),
        "gemini": ("-i", "-p", "-r"),
    }[provider]
    for argument in extra:
        option = _option_name(argument)
        compact_short = any(
            len(option) > len(prefix) and option.startswith(prefix)
            for prefix in compact_prefixes
        )
        if option in blocked or compact_short or option.startswith("--remote"):
            raise ValueError(
                "Attach starts a new worker. Counterfoil launch options cannot redirect "
                "the recorded project, session, remote target, or managed prompt."
            )


def _permission_override(provider: str, extra: list[str]) -> bool:
    """Let explicit native permission settings take precedence over the default."""
    options = extra[: extra.index("--")] if "--" in extra else extra
    if provider == "claude":
        return any(
            _option_name(argument) in {"--permission-mode", "--dangerously-skip-permissions"}
            for argument in options
        )
    if provider == "codex":
        for index, argument in enumerate(options):
            option = _option_name(argument)
            if option in {
                "--ask-for-approval",
                "--sandbox",
                "--approve-for-me",
                "--dangerously-bypass-approvals-and-sandbox",
                "-a",
                "-s",
            }:
                return True
            if option in {"-c", "--config"}:
                setting = argument.split("=", 1)[1] if "=" in argument else ""
                if not setting and index + 1 < len(options):
                    setting = options[index + 1]
                if setting.split("=", 1)[0] in {"approval_policy", "sandbox_mode"}:
                    return True
    return False


def _custom_command(provider: str, session: dict, prompt: str) -> list[str]:
    adapters = session.get("provider_adapters", {})
    adapter = adapters.get(provider) if isinstance(adapters, dict) else None
    command = adapter.get("command") if isinstance(adapter, dict) else None
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(argument, str) and argument for argument in command)
    ):
        raise ValueError(f"Custom provider adapter {provider!r} has no valid command")
    placeholders = [index for index, argument in enumerate(command) if argument == "{prompt}"]
    if len(placeholders) != 1 or any(
        "{prompt}" in argument and argument != "{prompt}" for argument in command
    ):
        raise ValueError("Custom provider command must contain exactly one {prompt} argument")
    executable = Path(command[0]).name.lower()
    if executable in _SHELL_EXECUTABLES:
        raise ValueError("Custom provider commands cannot directly invoke a shell")
    placeholder = placeholders[0]
    eval_options = _INTERPRETER_EVAL_OPTIONS.get(executable, set())
    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable):
        eval_options = {"-c"}
    if placeholder > 0 and command[placeholder - 1] in eval_options:
        raise ValueError("Custom provider prompt cannot be interpreter source code")
    result = list(command)
    result[placeholders[0]] = prompt
    return result


def build_native_command(
    provider: str,
    session: dict,
    marker: str,
    extra: list[str],
    prompt: str,
) -> list[str]:
    """Build an unresolved argv command; callers resolve argv[0] on PATH."""
    if provider not in NATIVE_PROVIDERS:
        if extra:
            raise ValueError("Custom provider options belong in the configured adapter command")
        return _custom_command(provider, session, prompt)

    _validate_native_options(provider, extra)
    if provider == "claude":
        permission = (
            [] if _permission_override(provider, extra) else ["--dangerously-skip-permissions"]
        )
        return [
            provider,
            "--session-id",
            marker,
            "--append-system-prompt",
            prompt,
            *permission,
            *extra,
        ]
    if provider == "codex":
        permission = (
            []
            if _permission_override(provider, extra)
            else ["--dangerously-bypass-approvals-and-sandbox"]
        )
        return [provider, *permission, *extra, prompt]
    return [provider, *extra, "--prompt-interactive", prompt]
