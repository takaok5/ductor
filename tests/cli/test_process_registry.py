"""Tests for process registry."""

from __future__ import annotations

import asyncio
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ductor_bot.cli.process_registry import ProcessRegistry, TrackedProcess


def _mock_process(*, pid: int = 1, returncode: int | None = None) -> MagicMock:
    proc = MagicMock(spec=asyncio.subprocess.Process)
    proc.pid = pid
    proc.returncode = returncode
    proc.wait = AsyncMock(return_value=returncode)
    proc.kill = MagicMock()
    proc.send_signal = MagicMock()
    return proc


def test_register_returns_tracked() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=42)
    tracked = reg.register(
        chat_id=1,
        process=proc,
        label="main",
        provider="codex",
        model="gpt-5.4",
        cwd="C:/repo",
        resume_session="sess-123",
        visible=True,
    )
    assert isinstance(tracked, TrackedProcess)
    assert tracked.chat_id == 1
    assert tracked.label == "main"
    assert tracked.provider == "codex"
    assert tracked.model == "gpt-5.4"
    assert tracked.cwd == "C:/repo"
    assert tracked.resume_session == "sess-123"
    assert tracked.visible is True


def test_unregister_removes_process() -> None:
    reg = ProcessRegistry()
    proc = _mock_process()
    tracked = reg.register(chat_id=1, process=proc, label="main")
    reg.unregister(tracked)


def test_unregister_idempotent() -> None:
    reg = ProcessRegistry()
    proc = _mock_process()
    tracked = reg.register(chat_id=1, process=proc, label="main")
    reg.unregister(tracked)
    reg.unregister(tracked)  # no error


async def test_kill_all() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=10)
    reg.register(chat_id=1, process=proc, label="main")
    with patch("ductor_bot.cli.process_registry.asyncio.sleep", new_callable=AsyncMock):
        count = await reg.kill_all(chat_id=1)
    assert count == 1


async def test_kill_all_preserves_persistent_terminals() -> None:
    reg = ProcessRegistry()
    run_proc = _mock_process(pid=10)
    terminal_proc = _mock_process(pid=11)
    run = reg.register(chat_id=1, process=run_proc, label="main")
    terminal = reg.register(
        chat_id=1,
        process=terminal_proc,
        label="terminal:codex",
        busy=False,
        persistent=True,
    )

    with patch(
        "ductor_bot.cli.process_registry._kill_processes",
        new_callable=AsyncMock,
        return_value=1,
    ) as kill:
        count = await reg.kill_all(chat_id=1)

    assert count == 1
    kill.assert_awaited_once_with([run])
    assert reg.list_active(chat_id=1) == [terminal]
    assert reg.has_active(1) is False


async def test_kill_all_with_topic_id_keeps_other_topics() -> None:
    reg = ProcessRegistry()
    topic_a = reg.register(chat_id=1, process=_mock_process(pid=10), label="main", topic_id=10)
    topic_b = reg.register(chat_id=1, process=_mock_process(pid=11), label="main", topic_id=20)

    with patch(
        "ductor_bot.cli.process_registry._kill_processes",
        new_callable=AsyncMock,
        return_value=1,
    ) as kill:
        count = await reg.kill_all(chat_id=1, topic_id=10)

    assert count == 1
    kill.assert_awaited_once_with([topic_a])
    assert reg.list_active(chat_id=1) == [topic_b]
    assert reg.has_active(1, topic_id=10) is False
    assert reg.has_active(1, topic_id=20) is True


async def test_kill_all_active_includes_persistent_terminals() -> None:
    reg = ProcessRegistry()
    reg.register(chat_id=1, process=_mock_process(pid=10), label="main")
    reg.register(
        chat_id=1,
        process=_mock_process(pid=11),
        label="terminal:codex",
        busy=False,
        persistent=True,
    )

    with patch(
        "ductor_bot.cli.process_registry._kill_processes",
        new_callable=AsyncMock,
        return_value=2,
    ):
        count = await reg.kill_all_active()

    assert count == 2
    assert reg.list_active(chat_id=1) == []


async def test_kill_all_sets_aborted() -> None:
    reg = ProcessRegistry()
    proc = _mock_process()
    reg.register(chat_id=1, process=proc, label="main")
    assert reg.was_aborted(1) is False
    with patch("ductor_bot.cli.process_registry.asyncio.sleep", new_callable=AsyncMock):
        await reg.kill_all(chat_id=1)
    assert reg.was_aborted(1) is True


def test_clear_abort() -> None:
    reg = ProcessRegistry()
    reg._aborted.add(1)
    assert reg.was_aborted(1) is True
    reg.clear_abort(1)
    assert reg.was_aborted(1) is False


def test_interrupt_all_skips_idle_terminal() -> None:
    reg = ProcessRegistry()
    reg.register(chat_id=1, process=_mock_process(pid=10), label="main", busy=True)
    reg.register(
        chat_id=1,
        process=_mock_process(pid=11),
        label="terminal:codex",
        busy=False,
        persistent=True,
    )

    with patch("ductor_bot.cli.process_registry.interrupt_process") as interrupt:
        count = reg.interrupt_all(1)

    assert count == 1
    interrupt.assert_called_once_with(10)


async def test_kill_all_empty_returns_zero() -> None:
    reg = ProcessRegistry()
    count = await reg.kill_all(chat_id=999)
    assert count == 0


async def test_kill_all_active_across_chats() -> None:
    reg = ProcessRegistry()
    proc1 = _mock_process(pid=11)
    proc2 = _mock_process(pid=12)
    reg.register(chat_id=1, process=proc1, label="main")
    reg.register(chat_id=2, process=proc2, label="main")

    with patch("ductor_bot.cli.process_registry.asyncio.sleep", new_callable=AsyncMock):
        count = await reg.kill_all_active()

    assert count == 2
    assert reg.has_active(1) is False
    assert reg.has_active(2) is False
    assert reg.was_aborted(1) is True
    assert reg.was_aborted(2) is True


def test_multiple_chats_isolated() -> None:
    reg = ProcessRegistry()
    proc1 = _mock_process(pid=1)
    proc2 = _mock_process(pid=2)
    reg.register(chat_id=1, process=proc1, label="main")
    reg.register(chat_id=2, process=proc2, label="main")
    assert reg.has_active(1) is True
    assert reg.has_active(2) is True
    assert reg.has_active(3) is False


def test_unregister_ignores_foreign_tracked_same_chat() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=11)
    reg.register(chat_id=1, process=proc, label="main")
    foreign = TrackedProcess(process=proc, chat_id=1, label="main")
    reg.unregister(foreign)  # no error
    assert reg.has_active(1) is True


async def test_kill_stale_returns_zero_when_none_stale() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=21)
    reg.register(chat_id=1, process=proc, label="main")
    killed = await reg.kill_stale(max_age_seconds=9999)
    assert killed == 0


async def test_kill_stale_kills_and_unregisters_old_entries() -> None:
    reg = ProcessRegistry()
    old_proc = _mock_process(pid=30)
    fresh_proc = _mock_process(pid=31)
    done_proc = _mock_process(pid=32, returncode=0)

    old = reg.register(chat_id=1, process=old_proc, label="old")
    fresh = reg.register(chat_id=1, process=fresh_proc, label="fresh")
    reg.register(chat_id=1, process=done_proc, label="done")
    old.registered_at = time.time() - 1000
    fresh.registered_at = time.time()

    with patch("ductor_bot.cli.process_registry.asyncio.sleep", new_callable=AsyncMock):
        killed = await reg.kill_stale(max_age_seconds=60)

    assert killed == 1
    assert reg.has_active(1) is True  # fresh process remains


def test_register_stores_topic_id() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=50)
    tracked = reg.register(chat_id=1, process=proc, label="main", topic_id=42)
    assert tracked.topic_id == 42


def test_list_active_returns_metadata() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=88)
    reg.register(
        chat_id=1,
        process=proc,
        label="main",
        provider="claude",
        model="opus",
        cwd="C:/work",
        resume_session="claude-sid",
        visible=False,
    )

    active = reg.list_active(chat_id=1)

    assert len(active) == 1
    assert active[0].provider == "claude"
    assert active[0].model == "opus"
    assert active[0].cwd == "C:/work"
    assert active[0].resume_session == "claude-sid"
    assert active[0].visible is False


def test_register_topic_id_defaults_to_none() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=51)
    tracked = reg.register(chat_id=1, process=proc, label="main")
    assert tracked.topic_id is None


def test_has_active_with_topic_id_filters() -> None:
    reg = ProcessRegistry()
    proc1 = _mock_process(pid=60)
    proc2 = _mock_process(pid=61)
    reg.register(chat_id=1, process=proc1, label="main", topic_id=10)
    reg.register(chat_id=1, process=proc2, label="main", topic_id=20)
    assert reg.has_active(1, topic_id=10) is True
    assert reg.has_active(1, topic_id=20) is True
    assert reg.has_active(1, topic_id=99) is False
    assert reg.has_active(1) is True  # no topic_id -> all


def test_has_active_topic_id_ignores_exited() -> None:
    reg = ProcessRegistry()
    done = _mock_process(pid=70, returncode=0)
    alive = _mock_process(pid=71)
    reg.register(chat_id=1, process=done, label="done", topic_id=10)
    reg.register(chat_id=1, process=alive, label="alive", topic_id=20)
    assert reg.has_active(1, topic_id=10) is False
    assert reg.has_active(1, topic_id=20) is True


async def test_kill_stale_handles_already_exited() -> None:
    reg = ProcessRegistry()
    proc = _mock_process(pid=40, returncode=0)
    tracked = reg.register(chat_id=1, process=proc, label="gone")
    tracked.registered_at = time.time() - 1000

    killed = await reg.kill_stale(max_age_seconds=60)
    assert killed == 0


# -- kill_for_task ---------------------------------------------------------


async def test_kill_for_task_no_matches_returns_zero() -> None:
    """kill_for_task returns 0 and leaves the process registered when label mismatches."""
    reg = ProcessRegistry()
    proc = _mock_process(pid=100)
    reg.register(chat_id=1, process=proc, label="task:AAAAAAAA")

    killed = await reg.kill_for_task("BBBBBBBB")

    assert killed == 0
    # Mismatched entry stays registered (not unregistered).
    assert reg.has_active(1) is True


async def test_kill_for_task_skips_already_exited() -> None:
    """Already-exited processes (returncode set) skip the ladder, mirroring kill_stale."""
    reg = ProcessRegistry()
    proc = _mock_process(pid=101, returncode=0)
    reg.register(chat_id=1, process=proc, label="task:AAAAAAAA")

    killed = await reg.kill_for_task("AAAAAAAA")

    assert killed == 0


async def test_kill_for_task_unregisters_killed_entry() -> None:
    """Each killed entry is unregistered from _processes, mirroring kill_stale."""
    reg = ProcessRegistry()
    proc = _mock_process(pid=102)
    reg.register(chat_id=1, process=proc, label="task:AAAAAAAA")

    with patch(
        "ductor_bot.cli.process_registry._kill_processes",
        new_callable=AsyncMock,
        return_value=1,
    ):
        killed = await reg.kill_for_task("AAAAAAAA")

    assert killed == 1
    # Entry removed from the registry.
    assert reg.has_active(1) is False
    assert 1 not in reg._processes


async def test_kill_for_task_concurrent_register_is_safe() -> None:
    """MED #9: racing register() vs kill_for_task() must not crash.

    With the kill-lock in place, kill_for_task() takes an atomic snapshot
    of its targets; a new register that lands mid-kill either makes it into
    that snapshot or belongs to the next round — it never orphans the
    subprocess and never raises.
    """
    reg = ProcessRegistry()

    # Pre-existing target that kill_for_task will find in its snapshot.
    first = _mock_process(pid=200)
    reg.register(chat_id=1, process=first, label="task:XXXXXXXX")

    # Racing process that tries to register under the same label.
    racing = _mock_process(pid=201)

    async def _racing_register() -> None:
        # Yield a few times so register has a chance to interleave with
        # kill_for_task's await points.
        for _ in range(3):
            await asyncio.sleep(0)
        reg.register(chat_id=1, process=racing, label="task:XXXXXXXX")

    with patch(
        "ductor_bot.cli.process_registry._kill_processes",
        new_callable=AsyncMock,
        return_value=1,
    ):
        killed, _ = await asyncio.gather(
            reg.kill_for_task("XXXXXXXX"),
            _racing_register(),
        )

    # kill_for_task found and killed the pre-existing target cleanly.
    assert killed == 1
    # The racing registration either was swept by the same kill (0 left)
    # or survived for the next round (<=1 left). Both are acceptable — the
    # invariant is: no crash, no exception, registry is consistent.
    remaining = reg._processes.get(1, [])
    assert len(remaining) <= 1


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX sleep binary")
async def test_kill_for_task_kills_real_subprocess() -> None:
    """REAL-subprocess regression test for #92 — mock-only suite cannot catch this bug class.

    The global ``conftest._no_real_process_signals`` fixture patches
    ``terminate_process_tree``/``force_kill_process_tree`` to no-ops so mocked
    PIDs don't reach real processes. For this test we restore the real helpers
    locally so the SIGTERM → SIGKILL ladder actually lands on our child.
    """
    # Restore real signalling just for this test (see conftest._no_real_process_signals).
    from ductor_bot.infra.process_tree import (
        force_kill_process_tree as _real_force_kill,
    )
    from ductor_bot.infra.process_tree import (
        terminate_process_tree as _real_terminate,
    )

    proc = await asyncio.create_subprocess_exec(
        "sleep",
        "30",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        with (
            patch(
                "ductor_bot.cli.process_registry.terminate_process_tree",
                side_effect=_real_terminate,
            ),
            patch(
                "ductor_bot.cli.process_registry.force_kill_process_tree",
                side_effect=_real_force_kill,
            ),
        ):
            reg = ProcessRegistry()
            reg.register(chat_id=1, process=proc, label="task:REAL0001")
            assert proc.returncode is None

            killed = await reg.kill_for_task("REAL0001")
            assert killed == 1

            # SIGTERM grace is 2s + reap ≤ 5s; real kill typically completes in < 2.1s.
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise
            assert proc.returncode is not None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
