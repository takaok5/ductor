"""Shared Codex CLI flag helpers."""

from __future__ import annotations

CODEX_MULTI_AGENT_ARGS = ("--enable", "multi_agent")
CODEX_DANGEROUS_SANDBOX_ARG = "--dangerously-bypass-approvals-and-sandbox"


def codex_sandbox_flags(permission_mode: str, sandbox_mode: str) -> list[str]:
    """Return sandbox/approval flags for Codex."""
    if permission_mode == "bypassPermissions":
        return ["--dangerously-bypass-approvals-and-sandbox"]
    if sandbox_mode == "full-access":
        return ["--sandbox", "danger-full-access"]
    if sandbox_mode == "workspace-write":
        return ["--full-auto"]
    return ["--sandbox", sandbox_mode]


def with_codex_required_args(args: list[str]) -> list[str]:
    """Append required Codex feature flags if absent."""
    result = list(args)
    if not _has_pair(result, CODEX_MULTI_AGENT_ARGS):
        result.extend(CODEX_MULTI_AGENT_ARGS)
    return result


def with_codex_session_args(
    args: list[str],
    *,
    permission_mode: str,
    sandbox_mode: str,
) -> list[str]:
    """Append Codex feature and sandbox flags respecting runtime config."""
    result = with_codex_required_args(args)
    if not _has_sandbox_or_approval_flag(result):
        result = [*codex_sandbox_flags(permission_mode, sandbox_mode), *result]
    return result


def _has_pair(args: list[str], pair: tuple[str, str]) -> bool:
    return any(
        idx + 1 < len(args) and args[idx] == pair[0] and args[idx + 1] == pair[1]
        for idx in range(len(args))
    )


def _has_sandbox_or_approval_flag(args: list[str]) -> bool:
    flags = {
        CODEX_DANGEROUS_SANDBOX_ARG,
        "--sandbox",
        "--full-auto",
        "--ask-for-approval",
        "--approval-policy",
    }
    return any(arg in flags for arg in args)
