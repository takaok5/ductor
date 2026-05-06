"""Tests for Codex app-server notification translation."""

from __future__ import annotations

from ductor_bot.cli.codex_app_server_events import parse_codex_app_notification
from ductor_bot.cli.stream_events import (
    AssistantTextDelta,
    CompactBoundaryEvent,
    ResultEvent,
    SystemInitEvent,
    SystemStatusEvent,
    ThinkingEvent,
    ToolUseEvent,
)


def test_thread_started_maps_to_system_init() -> None:
    events = parse_codex_app_notification(
        {"method": "thread/started", "params": {"thread": {"id": "th-1"}}}
    )
    assert len(events) == 1
    assert isinstance(events[0], SystemInitEvent)
    assert events[0].session_id == "th-1"


def test_agent_message_delta_maps_to_assistant_text() -> None:
    events = parse_codex_app_notification(
        {"method": "item/agentMessage/delta", "params": {"delta": "Hello"}}
    )
    assert len(events) == 1
    assert isinstance(events[0], AssistantTextDelta)
    assert events[0].text == "Hello"


def test_reasoning_delta_maps_to_thinking() -> None:
    events = parse_codex_app_notification(
        {"method": "item/reasoning/textDelta", "params": {"delta": "thinking"}}
    )
    assert len(events) == 1
    assert isinstance(events[0], ThinkingEvent)
    assert events[0].text == "thinking"


def test_mcp_progress_maps_to_tool_use() -> None:
    events = parse_codex_app_notification(
        {"method": "item/mcpToolCall/progress", "params": {"message": "glob"}}
    )
    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "glob"


def test_command_execution_start_includes_command_summary() -> None:
    events = parse_codex_app_notification(
        {
            "method": "item/started",
            "params": {
                "item": {
                    "type": "commandExecution",
                    "command": "git status --short",
                }
            },
        }
    )

    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "Shell: git status --short"


def test_command_execution_start_reads_nested_event_item_command() -> None:
    events = parse_codex_app_notification(
        {
            "method": "item/started",
            "params": {
                "event": {
                    "item": {
                        "type": "command_execution",
                        "rawCommand": "pnpm --filter @tms/frontend typecheck",
                    }
                }
            },
        }
    )

    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "Shell: pnpm --filter @tms/frontend typecheck"


def test_exec_command_begin_includes_command_summary() -> None:
    events = parse_codex_app_notification(
        {
            "method": "codex/event/exec_command_begin",
            "params": {"cmd": "git diff --check"},
        }
    )

    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "Shell: git diff --check"


def test_command_execution_output_delta_does_not_emit_repeated_tool_use() -> None:
    events = parse_codex_app_notification(
        {
            "method": "item/commandExecution/outputDelta",
            "params": {
                "delta": "line 1\n",
                "item": {
                    "type": "commandExecution",
                    "command": "git status --short",
                },
            },
        }
    )

    assert events == []


def test_collab_agent_tool_call_maps_to_worker() -> None:
    events = parse_codex_app_notification(
        {
            "method": "item/started",
            "params": {
                "item": {
                    "type": "collabAgentToolCall",
                    "agentName": "code-reviewer",
                }
            },
        }
    )

    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "Worker: code-reviewer"


def test_task_tool_call_maps_to_worker() -> None:
    events = parse_codex_app_notification(
        {
            "method": "item/started",
            "params": {
                "item": {
                    "type": "toolCall",
                    "name": "Task",
                    "subagent_type": "explore",
                }
            },
        }
    )

    assert len(events) == 1
    assert isinstance(events[0], ToolUseEvent)
    assert events[0].tool_name == "Worker: explore"


def test_turn_completed_maps_to_result() -> None:
    events = parse_codex_app_notification(
        {"method": "turn/completed", "params": {"threadId": "th-2", "turn": {"status": "completed"}}}
    )
    assert len(events) == 1
    assert isinstance(events[0], ResultEvent)
    assert events[0].session_id == "th-2"
    assert events[0].is_error is False


def test_context_compacted_maps_to_boundary_and_status() -> None:
    events = parse_codex_app_notification({"method": "context/compacted", "params": {}})

    assert len(events) == 2
    assert isinstance(events[0], CompactBoundaryEvent)
    assert isinstance(events[1], SystemStatusEvent)
    assert events[1].status == "compacting"


def test_context_compaction_item_maps_to_boundary_and_status() -> None:
    events = parse_codex_app_notification(
        {"method": "item/started", "params": {"item": {"type": "contextCompaction"}}}
    )

    assert len(events) == 2
    assert isinstance(events[0], CompactBoundaryEvent)
    assert isinstance(events[1], SystemStatusEvent)
