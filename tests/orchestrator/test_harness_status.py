"""Tests for parsing project harness final status lines."""

from __future__ import annotations

from ductor_bot.orchestrator.harness_status import extract_harness_status


def test_extract_harness_status_from_final_line() -> None:
    status = extract_harness_status(
        "Verifica completata.\n\nSTATO: CICLO COMPLETATO - Attendo comando."
    )

    assert status is not None
    assert status.code == "CICLO COMPLETATO"
    assert status.detail == "Attendo comando."


def test_extract_harness_status_accepts_analysis_completed_with_em_dash_detail() -> None:
    status = extract_harness_status(
        "Analisi eseguita.\n\n"
        "STATO: ANALISI COMPLETATA \u2014 Ho individuato la prossima priorita, ma non ho modificato codice."
    )

    assert status is not None
    assert status.code == "ANALISI COMPLETATA"
    assert status.detail == "Ho individuato la prossima priorita, ma non ho modificato codice."


def test_extract_harness_status_accepts_analysis_completed_with_en_dash_detail() -> None:
    status = extract_harness_status(
        "Analisi eseguita.\n\n"
        "STATO: ANALISI COMPLETATA \u2013 Ho individuato la prossima priorita, ma non ho modificato codice."
    )

    assert status is not None
    assert status.code == "ANALISI COMPLETATA"
    assert status.detail == "Ho individuato la prossima priorita, ma non ho modificato codice."


def test_extract_harness_status_requires_final_non_empty_line() -> None:
    status = extract_harness_status("STATO: BLOCCATO - Serve decisione.\nAltro testo dopo")

    assert status is None
