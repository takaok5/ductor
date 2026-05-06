"""Deterministic dual-scope integration harness for multi-session routing."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from ductor_bot.infra.scope_limiter import ForegroundScopeLimiter
from ductor_bot.messenger.telegram.stream_mirror import MIRROR_INDEX_FILENAME, StreamMirror
from ductor_bot.orchestrator.selectors.repo_selector import repo_switch_guard_response
from ductor_bot.session.key import SessionKey
from ductor_bot.session.manager import SessionData
from ductor_bot.session.scope import ScopeKey
from ductor_bot.tasks.hub import TaskHub
from ductor_bot.tasks.models import TaskResult, TaskSubmit
from ductor_bot.tasks.registry import TaskRegistry
from tests.messenger.telegram.test_app import _make_message, _make_orchestrator, _make_tg_bot
from tests.utils.dual_scope import build_dual_scope_fixture


def _read_json(path: Path) -> dict[str, object]:
    import json

    return json.loads(path.read_text(encoding="utf-8"))


def _task_submit(scope: ScopeKey, *, prompt: str, name: str) -> TaskSubmit:
    return TaskSubmit(
        chat_id=scope.chat_id,
        prompt=prompt,
        message_id=1,
        thread_id=scope.topic_id,
        parent_agent="main",
        name=name,
        scope_id=scope.slug,
        repo_path=scope.repo_path,
        repo_id=scope.repo_id,
        provider_session_id=scope.provider_session_id,
    )


def _response(result: str, session_id: str) -> MagicMock:
    response = MagicMock()
    response.result = result
    response.session_id = session_id
    response.is_error = False
    response.timed_out = False
    response.num_turns = 1
    return response


async def test_dual_scope_e2e_no_cross_contamination(tmp_path: Path) -> None:
    fixture = build_dual_scope_fixture()
    scope_a = fixture.scope_a
    scope_b = fixture.scope_b

    limiter = ForegroundScopeLimiter(max_parallel_scopes=2)
    assert limiter.try_acquire(scope_a.slug).allowed is True
    assert limiter.try_acquire(scope_b.slug).allowed is True
    assert limiter.active_scope_ids == frozenset({scope_a.slug, scope_b.slug})

    release_a = asyncio.Event()
    release_b = asyncio.Event()

    async def _execute(request: object) -> MagicMock:
        prompt = getattr(request, "prompt", "")
        if prompt.startswith("prompt A"):
            await release_a.wait()
            return _response("result A", scope_a.provider_session_id)
        await release_b.wait()
        return _response("result B", scope_b.provider_session_id)

    cli = MagicMock()
    cli.execute = AsyncMock(side_effect=_execute)
    cli.resolve_provider = MagicMock(return_value=("codex", "gpt-5.5"))
    registry = TaskRegistry(tmp_path / "tasks.json", tmp_path / "tasks")
    config = MagicMock()
    config.enabled = True
    config.max_parallel = 2
    config.timeout_seconds = 30.0
    hub = TaskHub(
        registry,
        MagicMock(workspace=tmp_path),
        cli_service=cli,
        config=config,
    )
    delivered: list[TaskResult] = []
    delivered_event = asyncio.Event()

    async def _capture_result(result: TaskResult) -> None:
        delivered.append(result)
        delivered_event.set()

    hub.set_result_handler("main", _capture_result)

    task_a = hub.submit(_task_submit(scope_a, prompt="prompt A", name="Task A"))
    task_b = hub.submit(_task_submit(scope_b, prompt="prompt B", name="Task B"))
    await asyncio.sleep(0)

    release_b.set()
    await asyncio.wait_for(_wait_for_results(delivered, 1, delivered_event), timeout=2)
    assert delivered[0].task_id == task_b
    fixture.assert_binding(
        scope_b,
        repo_path=delivered[0].repo_path,
        provider_session_id=delivered[0].provider_session_id,
    )

    release_a.set()
    await asyncio.wait_for(_wait_for_results(delivered, 2, delivered_event), timeout=2)
    assert delivered[1].task_id == task_a
    fixture.assert_binding(
        scope_a,
        repo_path=delivered[1].repo_path,
        provider_session_id=delivered[1].provider_session_id,
    )

    mirror_a = StreamMirror(
        tmp_path / "stream_mirrors" / f"{scope_a.slug}.json",
        key=scope_a.session_key,
        input_message_id=101,
        prompt="prompt A",
        provider="codex",
        model="gpt-5.5",
        session_id=scope_a.provider_session_id,
        scope=scope_a,
        legacy_path=tmp_path / "stream_mirror.json",
        index_path=tmp_path / MIRROR_INDEX_FILENAME,
    )
    mirror_b = StreamMirror(
        tmp_path / "stream_mirrors" / f"{scope_b.slug}.json",
        key=scope_b.session_key,
        input_message_id=202,
        prompt="prompt B",
        provider="codex",
        model="gpt-5.5",
        session_id=scope_b.provider_session_id,
        scope=scope_b,
        legacy_path=tmp_path / "stream_mirror.json",
        index_path=tmp_path / MIRROR_INDEX_FILENAME,
    )
    mirror_a.begin()
    mirror_b.begin()
    index = _read_json(tmp_path / MIRROR_INDEX_FILENAME)
    mirrors = index["mirrors"]
    assert isinstance(mirrors, dict)
    assert set(mirrors) == {scope_a.slug, scope_b.slug}

    session_a = SessionData(
        scope_a.chat_id,
        topic_id=scope_a.topic_id,
        provider="codex",
        model="gpt-5.5",
        repo_name="repo-a",
        repo_path=scope_a.repo_path,
        provider_sessions={"codex": {"session_id": scope_a.provider_session_id}},
    )
    orch = MagicMock()
    orch._sessions.get_active = AsyncMock(return_value=session_a)
    orch.is_chat_busy = lambda chat_id, topic_id=None: chat_id == scope_a.chat_id and topic_id == scope_a.topic_id
    orch.task_hub = None
    orch.inflight_tracker.has_scope = lambda _scope_id: False
    blocked = await repo_switch_guard_response(
        orch,
        scope_a.session_key,
        "repo-c",
        "C:/repo-c",
    )
    assert blocked is not None
    assert "Repository switch blocked" in blocked.text

    tg_bot, _bot_instance = _make_tg_bot()
    app_orch = _make_orchestrator()
    app_orch._sessions.get_active = AsyncMock(return_value=session_a)
    tg_bot._orchestrator = app_orch
    key_a = SessionKey(chat_id=scope_a.chat_id, topic_id=scope_a.topic_id)
    key_b = SessionKey(chat_id=scope_b.chat_id, topic_id=scope_b.topic_id)
    await tg_bot._on_message(
        _make_message(
            chat_id=scope_a.chat_id,
            text="/plan safe change",
            topic_thread_id=scope_a.topic_id,
        )
    )
    draft = tg_bot._plan_mode_pending[key_a.lock_key]

    with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
        await tg_bot._route_special_callback(
            key_b,
            _make_message(chat_id=scope_b.chat_id, topic_thread_id=scope_b.topic_id),
            f"pln:approve:{draft.token}",
            thread_id=scope_b.topic_id,
        )

    mock_stream.assert_not_awaited()
    assert key_a.lock_key in tg_bot._plan_mode_pending
    await hub.shutdown()


def test_dual_scope_cap_blocks_third_scope() -> None:
    fixture = build_dual_scope_fixture()
    limiter = ForegroundScopeLimiter(max_parallel_scopes=2)
    scope_c = ScopeKey(
        transport="tg",
        chat_id=30,
        topic_id=303,
        repo_path="C:/repo-c",
        provider_session_id="thread-c",
    )

    assert limiter.try_acquire(fixture.scope_a.slug).allowed is True
    assert limiter.try_acquire(fixture.scope_b.slug).allowed is True

    third = limiter.try_acquire(scope_c.slug)

    assert third.allowed is False
    assert limiter.active_scope_ids == frozenset({fixture.scope_a.slug, fixture.scope_b.slug})


async def _wait_for_results(
    results: list[TaskResult],
    count: int,
    delivered_event: asyncio.Event,
) -> None:
    while len(results) < count:
        delivered_event.clear()
        await delivered_event.wait()
