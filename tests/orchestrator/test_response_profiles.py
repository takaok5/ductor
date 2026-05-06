"""Tests for response profile provider instructions."""

from __future__ import annotations

from ductor_bot.orchestrator.response_profiles import response_profile_instruction


def test_response_profile_instruction_preserves_project_protocols() -> None:
    instruction = response_profile_instruction("technical")

    assert "lower priority than workspace" in instruction
    assert "mandatory final status lines" in instruction
    assert "before any mandatory project final line" in instruction


def test_decision_profile_does_not_replace_project_final_line() -> None:
    instruction = response_profile_instruction("decision")

    assert "Scelta richiesta:" in instruction
    assert "before any mandatory project final line" in instruction
