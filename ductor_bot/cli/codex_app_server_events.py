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

    if method == "item/commandExecution/outputDelta":
        delta = params.get("delta")
        if isinstance(delta, str) and delta:
            return [ToolUseEvent(type="assistant", tool_name="bash")]
        return []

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
