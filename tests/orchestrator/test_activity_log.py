"""Tests for per-chat mobile activity feed."""

from __future__ import annotations

from ductor_bot.session.key import SessionKey


def test_activity_log_keeps_latest_events_per_chat_topic() -> None:
    from ductor_bot.orchestrator.activity_log import ActivityLog


    log = ActivityLog(limit=2)
    key = SessionKey(chat_id=1, topic_id=10)
    other = SessionKey(chat_id=1, topic_id=20)

    log.record(key, kind="prompt", status="started", title="first")
    log.record(key, kind="command", status="completed", title="second")
    log.record(key, kind="diff", status="viewed", title="third")
    log.record(other, kind="prompt", status="started", title="other")

    events = log.recent(key)

    assert [event.title for event in events] == ["third", "second"]
    assert [event.title for event in log.recent(other)] == ["other"]


def test_activity_log_formats_mobile_feed() -> None:
    from ductor_bot.orchestrator.activity_log import ActivityLog


    log = ActivityLog(limit=5)
    key = SessionKey(chat_id=1)
    log.record(key, kind="command", status="completed", title="/files", repo="ductor")

    text = log.format_recent(key, limit=3)

    assert "/files" in text
    assert "completed" in text
    assert "ductor" in text
