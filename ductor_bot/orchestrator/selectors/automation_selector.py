"""Telegram automation panel for tasks, schedules, loops, and webhook replies."""

from __future__ import annotations

from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt


def automation_selector_start(
    *,
    webhooks_enabled: bool,
    heartbeat_enabled: bool,
    auto_continue_enabled: bool = False,
    note: str = "",
) -> SelectorResponse:
    """Build the automation command center."""
    webhook_state = "attivi" if webhooks_enabled else "disattivati in config; imposta webhooks.enabled=true"
    loop_state = "attive" if heartbeat_enabled else "spente finche non crei una ripetizione"
    auto_continue_state = "attiva" if auto_continue_enabled else "spenta"
    auto_continue_button = "Auto continua OFF" if auto_continue_enabled else "Auto continua ON"
    auto_continue_data = "acn:off" if auto_continue_enabled else "acn:on"
    return SelectorResponse(
        text=fmt(
            "**Automazioni**",
            note,
            SEP,
            "Automazione = Ductor invia un messaggio al posto tuo piu tardi, ogni tot minuti, o quando arriva un webhook.",
            "Auto continua ON abilita e avvia subito un ciclo sicuro se la chat e libera.",
            SEP,
            "Scegli cosa deve fare Ductor:",
            "1. **Avvia lavoro ora**",
            "   Apre un lavoro separato adesso. Non continua questa chat. Risultato qui.",
            "2. **Programma a orario**",
            "   Salva un messaggio e lo invia agli orari scelti. Esempio: ogni mattina alle 09.",
            "3. **Ripeti ogni N min**",
            "   Rimanda lo stesso messaggio in questa chat ogni N minuti. Esempio: controlla se serve intervenire.",
            "4. **Webhook -> messaggio in chat**",
            "   Un sistema esterno chiama un URL e Ductor scrive un messaggio qui.",
            "5. **Webhook -> lavoro separato**",
            "   Un sistema esterno chiama un URL e Ductor avvia un lavoro a parte. Risultato qui.",
            SEP,
            "Gia automatico:",
            "- **Dopo risposta Codex**: se l'ultima riga e `STATO: ...`, Ductor mostra il messaggio giusto per quello stato.",
            "  Esempi: piano pronto, bloccato, verifica necessaria, ciclo completato.",
            "- **Auto continua**: quando la abiliti, Ductor parte subito se la chat e libera; poi continua da solo quando Codex chiude con `STATO: CICLO COMPLETATO` o `STATO: ANALISI COMPLETATA`.",
            "  Se Codex dimentica la riga `STATO: ...`, Ductor chiede a Codex di ripristinare il protocollo e continua solo se sicuro.",
            SEP,
            "Il messaggio salvato e il testo automatico che Ductor inviera.",
            f"Auto continua: `{auto_continue_state}`",
            f"Ripetizioni: `{loop_state}`",
            f"Webhook: `{webhook_state}`",
        ),
        buttons=ButtonGrid(
            rows=[
                [Button(auto_continue_button, auto_continue_data)],
                [Button("Avvia lavoro ora", "tnew:task")],
                [Button("Programma a orario", "tnew:cron"), Button("Ripeti ogni N min", "tnew:loop")],
                [Button("Webhook -> messaggio in chat", "tnew:webhook_wake")],
                [Button("Webhook -> lavoro separato", "tnew:webhook_task")],
                [Button("Vedi lavori", "qk:cmd:tasks"), Button("Gestisci orari", "qk:cmd:cron")],
            ]
        ),
    )
