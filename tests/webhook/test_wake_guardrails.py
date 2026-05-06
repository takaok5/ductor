"""Tests for webhook wake safety guardrails."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from ductor_bot.cli.codex_cache import CodexModelCache
from ductor_bot.config import AgentConfig, WebhookConfig
from ductor_bot.webhook.manager import WebhookManager
from ductor_bot.webhook.models import WebhookEntry
from ductor_bot.webhook.observer import WebhookObserver
from ductor_bot.workspace.paths import DuctorPaths


def _make_paths(tmp_path: Path) -> DuctorPaths:
    framework_root = tmp_path / "framework"
    paths = DuctorPaths(
        ductor_home=tmp_path / "home",
        home_defaults=framework_root / "workspace",
        framework_root=framework_root,
    )
    paths.cron_tasks_dir.mkdir(parents=True)
    return paths


def _make_codex_cache() -> CodexModelCache:
    return CodexModelCache(last_updated=datetime.now(UTC).isoformat(), models=[])


def _make_hook(**overrides: Any) -> WebhookEntry:
    defaults: dict[str, Any] = {
        "id": "wake-hook",
        "title": "Wake Hook",
        "description": "Testing wake guardrails",
        "mode": "wake",
        "prompt_template": "{{msg}}",
    }
    defaults.update(overrides)
    return WebhookEntry(**defaults)


async def test_wake_disabled_does_not_resume_main_session(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    manager = WebhookManager(hooks_path=paths.webhooks_path)
    manager.add_hook(_make_hook())
    observer = WebhookObserver(
        paths,
        manager,
        config=AgentConfig(
            allowed_user_ids=[100],
            webhooks=WebhookConfig(enabled=True, token="test-token", wake_enabled=False),
        ),
        codex_cache=_make_codex_cache(),
    )
    wake_handler = AsyncMock(return_value="should not run")
    observer.set_wake_handler(wake_handler)

    result = await observer._dispatch("wake-hook", {"msg": "hello"})

    assert result.status == "skipped:wake_disabled"
    assert result.mode == "wake"
    assert result.result_text == ""
    wake_handler.assert_not_awaited()

    hook = manager.get_hook("wake-hook")
    assert hook is not None
    assert hook.last_error == "skipped:wake_disabled"


async def test_wake_hourly_budget_limits_main_session_resumes(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    manager = WebhookManager(hooks_path=paths.webhooks_path)
    manager.add_hook(_make_hook())
    observer = WebhookObserver(
        paths,
        manager,
        config=AgentConfig(
            allowed_user_ids=[100],
            webhooks=WebhookConfig(
                enabled=True,
                token="test-token",
                wake_max_per_hour=1,
            ),
        ),
        codex_cache=_make_codex_cache(),
    )
    wake_handler = AsyncMock(return_value="wake response")
    observer.set_wake_handler(wake_handler)

    first = await observer._dispatch("wake-hook", {"msg": "first"})
    second = await observer._dispatch("wake-hook", {"msg": "second"})

    assert first.status == "success"
    assert second.status == "skipped:wake_rate_limited"
    wake_handler.assert_awaited_once()

    hook = manager.get_hook("wake-hook")
    assert hook is not None
    assert hook.trigger_count == 2
    assert hook.last_error == "skipped:wake_rate_limited"


async def test_cron_task_dispatch_preserves_hook_chat_topic_routing(tmp_path: Path) -> None:
    paths = _make_paths(tmp_path)
    manager = WebhookManager(hooks_path=paths.webhooks_path)
    manager.add_hook(
        _make_hook(
            mode="cron_task",
            task_folder="task-folder",
            chat_id=10,
            topic_id=33,
            transport="tg",
        )
    )
    observer = WebhookObserver(
        paths,
        manager,
        config=AgentConfig(webhooks=WebhookConfig(enabled=True, token="test-token")),
        codex_cache=_make_codex_cache(),
    )
    result_handler = AsyncMock()
    observer.set_result_handler(result_handler)

    with patch(
        "ductor_bot.webhook.observer.execute_in_task_folder",
        new_callable=AsyncMock,
        return_value=SimpleNamespace(result_text="task done", status="success"),
    ):
        result = await observer._dispatch("wake-hook", {"msg": "hello"})

    assert result.status == "success"
    assert result.chat_id == 10
    assert result.topic_id == 33
    assert result.transport == "tg"
    delivered = result_handler.call_args.args[0]
    assert delivered.chat_id == 10
    assert delivered.topic_id == 33
