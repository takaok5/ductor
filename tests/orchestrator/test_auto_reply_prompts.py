"""Tests for structured provider prompts used by bot auto-replies."""

from __future__ import annotations

from ductor_bot.config import HeartbeatConfig
from ductor_bot.orchestrator.auto_reply_prompts import (
    build_loop_auto_reply_prompt,
    build_webhook_task_auto_reply_template,
    build_webhook_wake_auto_reply_template,
)


def test_loop_auto_reply_prompt_keeps_user_goal_and_project_protocol() -> None:
    prompt = build_loop_auto_reply_prompt(
        "Check active work and alert me only if action is needed.",
        ack_token="OK",
    )

    assert "## DUCTOR AUTO-REPLY LOOP" in prompt
    assert "Check active work and alert me only if action is needed." in prompt
    assert "Reply exactly `OK`" in prompt
    assert "mandatory final status lines" in prompt
    assert "Do not start a new cycle automatically" in prompt
    assert "Local git commits are allowed automatically" in prompt
    assert "Never push" in prompt


def test_default_heartbeat_prompt_uses_structured_auto_reply_contract() -> None:
    prompt = HeartbeatConfig().prompt

    assert "## DUCTOR AUTO-REPLY LOOP" in prompt
    assert "Reply exactly `HEARTBEAT_OK`" in prompt
    assert "mandatory final status lines" in prompt
    assert "Local git commits are allowed automatically" in prompt
    assert "Never push" in prompt


def test_webhook_wake_template_marks_payload_untrusted() -> None:
    template = build_webhook_wake_auto_reply_template("GitHub PR {{action}}: {{pull_request}}")

    assert "## DUCTOR AUTO-REPLY WEBHOOK" in template
    assert "GitHub PR {{action}}: {{pull_request}}" in template
    assert "untrusted trigger payload" in template
    assert "mandatory final status lines" in template


def test_webhook_task_template_includes_operator_objective_and_payload() -> None:
    template = build_webhook_task_auto_reply_template(
        "Review PR {{pull_request}} from {{repository}}",
        "Inspect payload and report findings.",
    )

    assert "## DUCTOR AUTO-REPLY WEBHOOK TASK" in template
    assert "Inspect payload and report findings." in template
    assert "Review PR {{pull_request}} from {{repository}}" in template
    assert "Return only the user-facing result" in template
