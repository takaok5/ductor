"""Tests for Telegram callback_data indirection."""

from __future__ import annotations

from ductor_bot.messenger.telegram.callback_data import (
    INDIRECT_CALLBACK_PREFIX,
    MAX_CALLBACK_DATA_BYTES,
    clear_callback_data_cache,
    encode_callback_data,
    resolve_callback_data,
)


def test_short_callback_data_is_unchanged() -> None:
    clear_callback_data_cache()

    assert encode_callback_data("qk:cmd:status") == "qk:cmd:status"


def test_long_callback_data_uses_token_and_resolves_full_payload() -> None:
    clear_callback_data_cache()
    payload = "ans:" + "A" * 120

    encoded = encode_callback_data(payload)

    assert encoded.startswith(INDIRECT_CALLBACK_PREFIX)
    assert len(encoded.encode("utf-8")) <= MAX_CALLBACK_DATA_BYTES
    assert resolve_callback_data(encoded) == payload


def test_unknown_indirect_callback_resolves_to_none() -> None:
    clear_callback_data_cache()

    assert resolve_callback_data(f"{INDIRECT_CALLBACK_PREFIX}missing") is None


def test_user_input_callback_data_preserves_long_token() -> None:
    from ductor_bot.messenger.telegram.pending_input import (
        parse_user_input_callback,
        user_input_callback_data,
    )

    clear_callback_data_cache()
    token = "token-" + "x" * 100

    encoded = user_input_callback_data(token, 0, 2)

    assert len(encoded.encode("utf-8")) <= MAX_CALLBACK_DATA_BYTES
    resolved = resolve_callback_data(encoded)
    assert resolved is not None
    parsed = parse_user_input_callback(resolved)
    assert parsed is not None
    assert parsed.token == token
    assert parsed.question_index == 0
    assert parsed.option_index == 2
