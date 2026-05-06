"""Translate Codex app-server notifications into existing StreamEvent models."""

from __future__ import annotations

from typing import Any

from ductor_bot.cli.stream_events import (
    AssistantTextDelta,
    CompactBoundaryEvent,
    ResultEvent,
    StreamEvent,
    SystemInitEvent,
    SystemStatusEvent,
    ThinkingEvent,
    ToolUseEvent,
)


def parse_codex_app_notification(notification: dict[str, Any]) -> list[StreamEvent]:  # noqa: C901, PLR0911, PLR0912
    method = notification.get("method")
    params = notification.get("params", {})
    if not isinstance(params, dict):
        return []

    if method == "thread/started":
        thread = params.get("thread", {})
        if isinstance(thread, dict):
            thread_id = thread.get("id")
            if isinstance(thread_id, str):
                return [SystemInitEvent(type="system", subtype="init", session_id=thread_id)]
        return []

    if method == "item/agentMessage/delta":
        delta = params.get("delta")
        if isinstance(delta, str) and delta:
            return [AssistantTextDelta(type="assistant", text=delta)]
        return []

    if method == "item/reasoning/textDelta":
        delta = params.get("delta")
        if isinstance(delta, str) and delta:
            return [ThinkingEvent(type="assistant", text=delta)]
        return []

    if method in {
        "item/commandExecution/outputDelta",
        "item/command_execution/outputDelta",
        "codex/event/exec_command_output_delta",
    }:
        # Output chunks can arrive dozens of times for one shell command; tool
        # visibility is emitted once from item/started instead.
        return []

    if method in {
        "item/commandExecution/started",
        "item/command_execution/started",
        "codex/event/exec_command_begin",
        "codex/event/exec_command_start",
    }:
        event = _tool_event_from_payload(params, default_type="commandExecution")
        return [event] if event is not None else []

    if method == "item/mcpToolCall/progress":
        message = params.get("message")
        if isinstance(message, str) and message:
            return [ToolUseEvent(type="assistant", tool_name=message)]
        return []

    if method in {"context/compacted", "contextCompacted"}:
        return [
            CompactBoundaryEvent(type="system", subtype="compact_boundary", trigger="codex"),
            SystemStatusEvent(type="system", subtype="status", status="compacting"),
        ]

    if method in {"item/started", "item/completed"}:
        item = params.get("item", {})
        if isinstance(item, dict) and item.get("type") == "contextCompaction":
            return [
                CompactBoundaryEvent(type="system", subtype="compact_boundary", trigger="codex"),
                SystemStatusEvent(type="system", subtype="status", status="compacting"),
            ]
        if method == "item/started" and isinstance(item, dict):
            event = _tool_event_from_payload(params)
            return [event] if event is not None else []
        return []

    if method == "turn/completed":
        thread_id = params.get("threadId")
        turn = params.get("turn", {})
        if not isinstance(turn, dict):
            return []
        status = turn.get("status")
        error = turn.get("error")
        is_error = status == "failed"
        result_text = ""
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                result_text = message
        return [
            ResultEvent(
                type="result",
                session_id=thread_id if isinstance(thread_id, str) else None,
                result=result_text,
                is_error=is_error,
            )
        ]

    return []


def _tool_event_from_payload(
    params: dict[str, Any],
    *,
    default_type: str = "",
) -> ToolUseEvent | None:
    item = _dict_value(params.get("item"))
    event = _dict_value(params.get("event"))
    event_item = _dict_value(event.get("item"))
    sources = [item, params, event, event_item]
    item_type = _normalize_type(_first_string_from_sources(sources, "type") or default_type)
    label = ""
    if item_type == "commandexecution":
        command = _shorten(
            _first_string_from_sources(
                sources,
                "command",
                "cmd",
                "commandLine",
                "command_line",
                "raw_command",
                "rawCommand",
                "invocation",
                "input",
                "fullCommand",
                "full_command",
            )
        )
        label = f"Shell: {command}" if command else "Shell"
    elif item_type == "toolcall":
        name = _first_string_from_sources(sources, "name", "toolName", "tool_name") or "Tool"
        if name.lower() in {"task", "agent", "subagent", "worker"}:
            worker = _first_string_from_sources(
                sources,
                "subagent_type",
                "agent",
                "agentName",
                "agent_name",
                "description",
            )
            label = f"Worker: {worker or name}"
        else:
            label = name
    elif item_type == "mcptoolcall":
        server = _first_string_from_sources(sources, "server", "serverName", "server_name")
        tool = _first_string_from_sources(sources, "name", "toolName", "tool_name") or "MCP tool"
        label = f"{server}.{tool}" if server else tool
    elif item_type in {"collabtoolcall", "collabagenttoolcall", "subagent", "worker"}:
        worker = _first_string_from_sources(
            sources,
            "agent",
            "agentName",
            "agent_name",
            "subagent_type",
            "name",
            "toolName",
            "tool_name",
            "title",
        )
        label = f"Worker: {worker}" if worker else "Worker"
    elif item_type == "filechange":
        path = _first_string_from_sources(sources, "path", "file", "filePath", "file_path")
        label = f"Edit: {path}" if path else "Edit"
    elif item_type == "diff":
        label = "Diff"
    if not label:
        return None
    return ToolUseEvent(type="assistant", tool_name=_shorten(label))


def _dict_value(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _normalize_type(value: object) -> str:
    return value.replace("_", "").replace("-", "").lower() if isinstance(value, str) else ""


def _first_string(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _first_string_from_sources(sources: list[dict[str, Any]], *keys: str) -> str:
    for source in sources:
        value = _first_string(source, *keys)
        if value:
            return value
    return ""


def _shorten(value: str, *, limit: int = 120) -> str:
    normalized = " ".join(value.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."
