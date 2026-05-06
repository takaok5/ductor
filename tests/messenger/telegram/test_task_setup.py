"""Tests for Telegram task/trigger setup helpers."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ductor_bot.config import AgentConfig, HeartbeatConfig, WebhookConfig
from ductor_bot.cron.manager import CronManager
from ductor_bot.messenger.telegram.task_setup import (
    ParsedTaskSetup,
    TaskSetupWizard,
    apply_wizard_answer,
    create_from_setup,
    parse_setup_message,
    wizard_prompt,
)
from ductor_bot.orchestrator.selectors.models import SelectorResponse
from ductor_bot.orchestrator.selectors.task_selector import task_selector_start
from ductor_bot.session.key import SessionKey
from ductor_bot.tasks.models import TaskSubmit
from ductor_bot.webhook.manager import WebhookManager
from ductor_bot.webhook.models import render_template
from ductor_bot.workspace.paths import DuctorPaths


def _button_callbacks(resp: SelectorResponse) -> list[str]:
    buttons = resp.buttons
    assert buttons is not None
    return [button.callback_data for row in buttons.rows for button in row]


def test_tasks_panel_shows_creation_buttons() -> None:
    hub = MagicMock()
    hub.registry.list_all.return_value = []

    resp = task_selector_start(hub, chat_id=1)

    assert _button_callbacks(resp) == [
        "tnew:task",
        "tnew:cron",
        "tnew:loop",
        "tnew:webhook_wake",
        "tnew:webhook_task",
    ]
    assert "Avvia lavoro ora" in resp.text
    assert "Continua ora" in resp.text


def test_automation_panel_shows_task_schedule_loop_and_webhooks() -> None:
    from ductor_bot.orchestrator.selectors.automation_selector import automation_selector_start

    resp = automation_selector_start(webhooks_enabled=False, heartbeat_enabled=False)

    callbacks = _button_callbacks(resp)
    assert callbacks[:6] == [
        "acn:on",
        "tnew:task",
        "tnew:cron",
        "tnew:loop",
        "tnew:webhook_wake",
        "tnew:webhook_task",
    ]
    assert "Webhook: `disattivati in config;" in resp.text
    assert "imposta webhooks.enabled=true" in resp.text
    assert "Auto continua ON abilita e avvia subito" in resp.text
    assert "testo automatico che Ductor inviera" in resp.text
    assert "Dopo risposta Codex" in resp.text
    assert "STATO: ..." in resp.text
    assert "STATO: ANALISI COMPLETATA" in resp.text
    assert "Auto continua: `spenta`" in resp.text


def test_parse_setup_message_accepts_key_value_and_shortcut_forms() -> None:
    cron = parse_setup_message(
        "cron",
        "Name: Morning report\nSchedule: 0 9 * * 1-5\nPrompt: Generate summary",
    )
    loop = parse_setup_message(
        "loop",
        "Name: Ops loop\nInterval: 15 min\nPrompt: Check active work\nQuiet hours: 22-7",
    )
    wake = parse_setup_message("webhook_wake", "PR wake | Review {{action}}")

    assert cron.name == "Morning report"
    assert cron.schedule == "0 9 * * 1-5"
    assert cron.prompt == "Generate summary"
    assert loop.name == "Ops loop"
    assert loop.interval_minutes == 15
    assert loop.prompt == "Check active work"
    assert loop.quiet_start == 22
    assert loop.quiet_end == 7
    assert wake.name == "PR wake"
    assert wake.template == "Review {{action}}"


def test_parse_setup_message_accepts_italian_keys() -> None:
    cron = parse_setup_message(
        "cron",
        "Nome: Report mattina\nOrario: 0 9 * * 1-5\nMessaggio: Genera riepilogo\nFuso orario: Europe/Rome",
    )
    loop = parse_setup_message(
        "loop",
        "Nome: Controllo\nIntervallo: 15 min\nMessaggio: Controlla lavori\nOre silenziose: 22-7",
    )
    wake = parse_setup_message("webhook_wake", "Nome: PR\nModello: Review {{action}}")

    assert cron.name == "Report mattina"
    assert cron.schedule == "0 9 * * 1-5"
    assert cron.prompt == "Genera riepilogo"
    assert cron.timezone == "Europe/Rome"
    assert loop.name == "Controllo"
    assert loop.interval_minutes == 15
    assert loop.prompt == "Controlla lavori"
    assert loop.quiet_start == 22
    assert loop.quiet_end == 7
    assert wake.name == "PR"
    assert wake.template == "Review {{action}}"


def test_loop_wizard_guides_step_by_step_until_complete() -> None:
    wizard = TaskSetupWizard(kind="loop")

    assert "Passo 1 di 3" in wizard_prompt(wizard)
    assert "Nome" in wizard_prompt(wizard)
    assert apply_wizard_answer(wizard, "Ops loop") is None
    assert "Passo 2 di 3" in wizard_prompt(wizard)
    assert "Intervallo" in wizard_prompt(wizard)
    assert apply_wizard_answer(wizard, "15 min") is None
    assert "Passo 3 di 3" in wizard_prompt(wizard)
    assert "Messaggio da ripetere" in wizard_prompt(wizard)
    assert "Ductor rimandera" in wizard_prompt(wizard)

    parsed = apply_wizard_answer(wizard, "Check active work")

    assert parsed is not None
    assert parsed.name == "Ops loop"
    assert parsed.interval_minutes == 15
    assert parsed.prompt == "Check active work"


def test_loop_wizard_accepts_one_message_shortcut_at_first_step() -> None:
    wizard = TaskSetupWizard(kind="loop")

    parsed = apply_wizard_answer(wizard, "Ops loop | 15 | Check active work")

    assert parsed is not None
    assert parsed.name == "Ops loop"
    assert parsed.interval_minutes == 15
    assert parsed.prompt == "Check active work"
    assert wizard.step_index == 3
    assert wizard.fields["name"] == "Ops loop"
    assert wizard.fields["interval"] == "15"
    assert wizard.fields["prompt"] == "Check active work"


def test_wizard_rejects_invalid_interval_without_advancing() -> None:
    wizard = TaskSetupWizard(kind="loop")
    assert apply_wizard_answer(wizard, "Ops loop") is None

    with pytest.raises(ValueError, match="intervallo"):
        apply_wizard_answer(wizard, "soon")

    assert "Passo 2 di 3" in wizard_prompt(wizard)


def test_webhook_task_wizard_collects_template_then_prompt() -> None:
    wizard = TaskSetupWizard(kind="webhook_task")

    assert apply_wizard_answer(wizard, "PR review") is None
    assert apply_wizard_answer(wizard, "Review PR {{pull_request}}") is None
    parsed = apply_wizard_answer(wizard, "Inspect and report findings")

    assert parsed is not None
    assert parsed.name == "PR review"
    assert parsed.template == "Review PR {{pull_request}}"
    assert parsed.prompt == "Inspect and report findings"


def test_webhook_task_wizard_accepts_one_message_key_value_form() -> None:
    wizard = TaskSetupWizard(kind="webhook_task")

    parsed = apply_wizard_answer(
        wizard,
        "Name: PR review\nTemplate: Review PR {{pull_request}}\nPrompt: Inspect and report findings",
    )

    assert parsed is not None
    assert parsed.name == "PR review"
    assert parsed.template == "Review PR {{pull_request}}"
    assert parsed.prompt == "Inspect and report findings"
    assert wizard.step_index == 3


def test_create_background_task_submits_task_hub_entry() -> None:
    orch = MagicMock()
    orch.task_hub.submit.return_value = "task-123"
    key = SessionKey(chat_id=10, topic_id=33)

    result = create_from_setup(
        orch,
        key,
        "task",
        ParsedTaskSetup(name="Audit", prompt="Check risks"),
        message_id=44,
        parent_agent="main",
    )

    submitted = orch.task_hub.submit.call_args.args[0]
    assert isinstance(submitted, TaskSubmit)
    assert submitted.chat_id == 10
    assert submitted.thread_id == 33
    assert submitted.message_id == 44
    assert submitted.parent_agent == "main"
    assert submitted.name == "Audit"
    assert submitted.prompt == "Check risks"
    assert submitted.priority == "background"
    assert "task-123" in result


def test_create_cron_trigger_adds_job_and_workspace(tmp_path: Path) -> None:
    paths = DuctorPaths(ductor_home=tmp_path)
    paths.cron_tasks_dir.mkdir(parents=True)
    orch = SimpleNamespace(
        paths=paths,
        config=AgentConfig(user_timezone="Europe/Rome"),
        _cron_manager=CronManager(jobs_path=paths.cron_jobs_path),
        _observers=SimpleNamespace(cron=MagicMock()),
    )
    key = SessionKey(chat_id=10, topic_id=33)

    result = create_from_setup(
        orch,
        key,
        "cron",
        ParsedTaskSetup(
            name="Morning Report",
            schedule="0 9 * * 1-5",
            prompt="Generate summary",
            timezone="Europe/Rome",
        ),
        message_id=44,
        parent_agent="main",
    )

    jobs = orch._cron_manager.list_jobs()
    assert len(jobs) == 1
    job = jobs[0]
    assert job.id == "tg-cron-morning-report"
    assert job.title == "Morning Report"
    assert job.schedule == "0 9 * * 1-5"
    assert job.chat_id == 10
    assert job.topic_id == 33
    assert (paths.cron_tasks_dir / job.task_folder / "TASK_DESCRIPTION.md").is_file()
    orch._observers.cron.request_reschedule.assert_called_once()
    assert "Programmazione creata" in result


def test_create_loop_target_updates_heartbeat_config(tmp_path: Path) -> None:
    paths = DuctorPaths(ductor_home=tmp_path)
    paths.config_dir.mkdir(parents=True)
    paths.config_path.write_text(
        json.dumps({"telegram_token": "test:token", "allowed_user_ids": [10]}),
        encoding="utf-8",
    )
    orch = SimpleNamespace(
        paths=paths,
        config=AgentConfig(heartbeat=HeartbeatConfig(enabled=False, interval_minutes=30)),
    )

    result = create_from_setup(
        orch,
        SessionKey(chat_id=10, topic_id=33),
        "loop",
        ParsedTaskSetup(
            name="Ops loop",
            prompt="Check active work",
            interval_minutes=15,
            ack_token="OK",
            quiet_start=22,
            quiet_end=7,
        ),
        message_id=44,
        parent_agent="main",
    )

    assert orch.config.heartbeat.enabled is True
    assert orch.config.heartbeat.targets_only is True
    assert len(orch.config.heartbeat.group_targets) == 1
    target = orch.config.heartbeat.group_targets[0]
    assert target.chat_id == 10
    assert target.topic_id == 33
    assert target.prompt is not None
    assert "## DUCTOR AUTO-REPLY LOOP" in target.prompt
    assert "Check active work" in target.prompt
    assert "Reply exactly `OK`" in target.prompt
    assert target.interval_minutes == 15
    data = json.loads(paths.config_path.read_text(encoding="utf-8"))
    assert data["heartbeat"]["targets_only"] is True
    assert "Ripetizione creata" in result


def test_create_webhook_wake_adds_bearer_hook(tmp_path: Path) -> None:
    paths = DuctorPaths(ductor_home=tmp_path)
    orch = SimpleNamespace(
        paths=paths,
        config=AgentConfig(webhooks=WebhookConfig(enabled=True, port=8999)),
        _webhook_manager=WebhookManager(hooks_path=paths.webhooks_path),
    )

    result = create_from_setup(
        orch,
        SessionKey(chat_id=10),
        "webhook_wake",
        ParsedTaskSetup(name="PR Wake", template="PR {{action}}"),
        message_id=44,
        parent_agent="main",
    )

    hooks = orch._webhook_manager.list_hooks()
    assert len(hooks) == 1
    hook = hooks[0]
    assert hook.id == "tg-wake-pr-wake"
    assert hook.mode == "wake"
    assert "## DUCTOR AUTO-REPLY WEBHOOK" in hook.prompt_template
    assert "PR {{action}}" in hook.prompt_template
    assert "untrusted trigger payload" in hook.prompt_template
    assert "PR opened" in render_template(hook.prompt_template, {"action": "opened"})
    assert hook.auth_mode == "bearer"
    assert hook.token
    assert "http://127.0.0.1:8999/hooks/tg-wake-pr-wake" in result


def test_create_webhook_task_adds_hook_and_workspace(tmp_path: Path) -> None:
    paths = DuctorPaths(ductor_home=tmp_path)
    paths.cron_tasks_dir.mkdir(parents=True)
    orch = SimpleNamespace(
        paths=paths,
        config=AgentConfig(webhooks=WebhookConfig(enabled=True)),
        _webhook_manager=WebhookManager(hooks_path=paths.webhooks_path),
    )

    result = create_from_setup(
        orch,
        SessionKey(chat_id=10, topic_id=33),
        "webhook_task",
        ParsedTaskSetup(
            name="PR Review",
            template="Review {{pull_request}}",
            prompt="Inspect payload",
        ),
        message_id=44,
        parent_agent="main",
    )

    hooks = orch._webhook_manager.list_hooks()
    assert len(hooks) == 1
    hook = hooks[0]
    assert hook.id == "tg-cron-task-pr-review"
    assert hook.mode == "cron_task"
    assert hook.task_folder == "tg-hook-task-pr-review"
    assert hook.chat_id == 10
    assert hook.topic_id == 33
    assert hook.transport == "tg"
    assert "## DUCTOR AUTO-REPLY WEBHOOK TASK" in hook.prompt_template
    assert "Review {{pull_request}}" in hook.prompt_template
    assert "Inspect payload" in hook.prompt_template
    assert "Review PR-42" in render_template(hook.prompt_template, {"pull_request": "PR-42"})
    assert (paths.cron_tasks_dir / hook.task_folder / "TASK_DESCRIPTION.md").is_file()
    assert "Area lavoro: `cron_tasks/tg-hook-task-pr-review`" in result
    assert "Consegna: questa chat/topic Telegram" in result
