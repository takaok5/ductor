# Telegram Mobile UX Audit - 2026-04-30

## Scope

Reviewed the Telegram bot surfaces that affect real smartphone operation:

- persistent reply keyboard and inline command palette;
- quick commands, stale callbacks, queue/busy behavior;
- pending Codex `request_user_input` routing;
- automation setup for tasks, loops, cron, and webhooks;
- post-run follow-up controls;
- provider-facing auto-reply prompts.

## Fixed In This Cycle

- Pending provider input now ignores Telegram controls and slash commands, so mobile taps such as `Control Panel`, `Files`, `/stop`, or `/status` are not consumed as Codex answers.
- Unknown `w:*` welcome callbacks and unknown `qk:*` quick callbacks now fail closed with the same visible “Button expired” panel used for other stale buttons.
- Post-run `Continue` now sends a structured safe continuation prompt instead of the ambiguous literal `Continue`.
- The first immediate loop run after setup now uses the same structured auto-reply prompt that is stored for later heartbeat runs.
- Automation panel text no longer implies webhook creation enables the webhook server; it states when `webhooks.enabled` is still disabled.
- Webhook setup labels now clarify that the template is a payload message template using top-level JSON fields.
- Persistent keyboard is smartphone-oriented: max two buttons per row, `Status` and `Repo` are directly available, and `/stop_all` is visible only while busy.
- Command palette labels distinguish `Session Task` from `Session List`.
- Telegram service states now have a central contract in `ductor_bot/messenger/telegram/ux_state.py` for `busy`, `queued`, `needs_input`, `completed`, `blocked`, and `expired` surfaces.
- Queue indicators now show a canonical queued state, queue position, prompt preview, and a clearer `Cancel this queued prompt` action.
- Destructive bulk actions now require a second confirmation tap before execution: task `Cancel All`, task `Delete Finished`, cron `All ON`, and cron `All OFF`.
- Telegram callback payloads that exceed the 64-byte limit now use an in-memory `cbx:` indirection token, preserving the full action payload for answer buttons, named-session buttons, selectors, pending Codex input, queue controls, and file browser navigation.
- Webhook task triggers created from Telegram now persist their originating chat/topic/transport and deliver cron-task results back there; legacy hooks without routing data keep the previous broadcast behavior.
- Automatic Telegram file attachment fan-out is now capped at three files per response; overflow is summarized in one compact message that points users to `/files`.
- Setup wizards now accept a complete key-value form or pipe shortcut on the first answer, so mobile users can paste the whole task/cron/loop/webhook setup in one message.
- Post-run controls and automation/task panels now explicitly distinguish `Continue Now` for the current chat from `Set Auto-Prompts` for future loops/schedules/webhooks, and explain that tasks are separate background runs.

## Verification

- `python -m pytest tests/messenger/telegram/test_app.py tests/messenger/telegram/test_sender.py tests/messenger/telegram/test_task_setup.py` -> 218 passed.
- `python -m pytest tests/messenger/telegram/test_middleware.py tests/messenger/telegram/test_callbacks.py tests/orchestrator/test_auto_reply_prompts.py tests/orchestrator/test_response_profiles.py tests/webhook/test_wake_guardrails.py tests/heartbeat/test_observer.py::TestHeartbeatObserverTick::test_tick_delivers_alert` -> 107 passed.
- `ruff check` on touched Telegram/task setup files -> passed.
- `mypy` on touched source files -> passed.
- Follow-up UX-state verification: `python -m pytest tests/messenger/telegram/test_ux_state.py tests/messenger/telegram/test_app.py tests/messenger/telegram/test_middleware.py tests/messenger/telegram/test_callbacks.py tests/messenger/telegram/test_sender.py tests/messenger/telegram/test_task_setup.py` -> 320 passed.
- Destructive-confirmation verification: `python -m pytest tests/orchestrator/test_task_selector.py tests/orchestrator/test_cron_selector.py tests/messenger/telegram/test_app.py tests/messenger/telegram/test_task_setup.py` -> 174 passed.
- Destructive-confirmation lint/typecheck: `ruff check ductor_bot/orchestrator/selectors/task_selector.py ductor_bot/orchestrator/selectors/cron_selector.py tests/orchestrator/test_task_selector.py tests/orchestrator/test_cron_selector.py` -> passed; `mypy ductor_bot/orchestrator/selectors/task_selector.py ductor_bot/orchestrator/selectors/cron_selector.py` -> passed.
- Callback indirection verification: `python -m pytest tests/messenger/telegram/test_callback_data.py tests/messenger/telegram/test_buttons.py tests/messenger/telegram/test_callbacks.py tests/messenger/telegram/test_file_browser.py tests/messenger/telegram/test_app.py tests/messenger/telegram/test_middleware.py tests/messenger/telegram/test_message_dispatch.py` -> 324 passed.
- Callback indirection lint/typecheck: `ruff check ductor_bot/messenger/telegram/callback_data.py ductor_bot/messenger/telegram/buttons.py ductor_bot/messenger/telegram/callbacks.py ductor_bot/messenger/telegram/file_browser.py ductor_bot/messenger/telegram/pending_input.py ductor_bot/messenger/telegram/middleware.py ductor_bot/messenger/telegram/app.py tests/messenger/telegram/test_callback_data.py tests/messenger/telegram/test_buttons.py tests/messenger/telegram/test_callbacks.py tests/messenger/telegram/test_file_browser.py tests/messenger/telegram/test_app.py` -> passed; `mypy ductor_bot/messenger/telegram/callback_data.py ductor_bot/messenger/telegram/buttons.py ductor_bot/messenger/telegram/callbacks.py ductor_bot/messenger/telegram/file_browser.py ductor_bot/messenger/telegram/pending_input.py ductor_bot/messenger/telegram/middleware.py ductor_bot/messenger/telegram/app.py` -> passed.
- Webhook task routing verification: `python -m pytest tests/webhook/test_models_schema.py tests/webhook/test_wake_guardrails.py tests/bus/test_adapters.py tests/bus/test_observers_wire.py tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_transport.py tests/messenger/matrix/test_transport.py` -> 116 passed.
- Webhook task routing lint/typecheck: `ruff check ductor_bot/webhook/models.py ductor_bot/webhook/observer.py ductor_bot/messenger/telegram/task_setup.py ductor_bot/bus/adapters.py ductor_bot/messenger/telegram/transport.py ductor_bot/messenger/matrix/transport.py tests/webhook/test_models_schema.py tests/webhook/test_wake_guardrails.py tests/bus/test_adapters.py tests/bus/test_observers_wire.py tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_transport.py tests/messenger/matrix/test_transport.py` -> passed; `mypy ductor_bot/webhook/models.py ductor_bot/webhook/observer.py ductor_bot/messenger/telegram/task_setup.py ductor_bot/bus/adapters.py ductor_bot/messenger/telegram/transport.py ductor_bot/messenger/matrix/transport.py` -> passed.
- File fan-out verification: `python -m pytest tests/messenger/telegram/test_sender.py tests/messenger/telegram/test_message_dispatch.py tests/messenger/telegram/test_transport.py` -> 89 passed.
- File fan-out lint/typecheck: `ruff check ductor_bot/messenger/telegram/sender.py tests/messenger/telegram/test_sender.py tests/messenger/telegram/test_message_dispatch.py tests/messenger/telegram/test_transport.py` -> passed; `mypy ductor_bot/messenger/telegram/sender.py` -> passed.
- One-message setup verification: `python -m pytest tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_app.py` -> 169 passed.
- One-message setup lint/typecheck: `ruff check ductor_bot/messenger/telegram/task_setup.py tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_app.py` -> passed; `mypy ductor_bot/messenger/telegram/task_setup.py` -> passed.
- Continue/auto-prompt wording verification: `python -m pytest tests/messenger/telegram/test_app.py tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_sender.py tests/orchestrator/test_task_selector.py` -> 228 passed.
- Continue/auto-prompt wording lint/typecheck: `ruff check ductor_bot/orchestrator/selectors/automation_selector.py ductor_bot/orchestrator/selectors/task_selector.py ductor_bot/messenger/telegram/app.py ductor_bot/messenger/telegram/task_setup.py ductor_bot/messenger/telegram/sender.py tests/messenger/telegram/test_app.py tests/messenger/telegram/test_task_setup.py tests/messenger/telegram/test_sender.py tests/orchestrator/test_task_selector.py` -> passed; `mypy ductor_bot/orchestrator/selectors/automation_selector.py ductor_bot/orchestrator/selectors/task_selector.py ductor_bot/messenger/telegram/app.py ductor_bot/messenger/telegram/task_setup.py ductor_bot/messenger/telegram/sender.py` -> passed.

Note: running `mypy` on the touched test files still reports existing test-suite typing gaps unrelated to runtime behavior, so source-file mypy was used as the typed gate for this cycle.

## Remaining Priority Backlog

1. Extend the central UX-state contract to Matrix once Telegram behavior is stable.
