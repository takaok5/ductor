"""Telegram task/trigger setup helpers."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from ductor_bot.config import HeartbeatTarget, update_config_file
from ductor_bot.cron.manager import CronJob
from ductor_bot.orchestrator.auto_reply_prompts import (
    build_loop_auto_reply_prompt,
    build_webhook_task_auto_reply_template,
    build_webhook_wake_auto_reply_template,
)
from ductor_bot.tasks.models import TaskSubmit
from ductor_bot.text.response_format import SEP, fmt
from ductor_bot.webhook.models import WebhookEntry
from ductor_bot.workspace.cron_tasks import create_cron_task

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

TaskSetupKind = Literal["task", "cron", "loop", "webhook_wake", "webhook_task"]
TaskSetupField = Literal["name", "schedule", "interval", "template", "prompt"]

_DEFAULT_CRON_INSTRUCTION = (
    "Read through TASK_DESCRIPTION.md and carry it out. Stay focused and complete the task neatly."
)
_KEY_RE = re.compile(r"^([a-z][a-z _-]*)\s*:\s*(.*)$", re.IGNORECASE)
_ALLOWED_KEYS = frozenset(
    {
        "name",
        "title",
        "schedule",
        "prompt",
        "template",
        "timezone",
        "interval",
        "interval_minutes",
        "ack",
        "ack_token",
        "quiet_start",
        "quiet_end",
        "quiet_hours",
    }
)
_KEY_ALIASES = {
    "ack": "ack",
    "conferma": "ack",
    "cron": "schedule",
    "fuso_orario": "timezone",
    "intervallo": "interval",
    "istruzione": "prompt",
    "messaggio": "prompt",
    "minuti": "interval",
    "modello": "template",
    "nome": "name",
    "orario": "schedule",
    "ore_silenziose": "quiet_hours",
    "pianificazione": "schedule",
    "risposta_ok": "ack",
    "testo": "prompt",
    "titolo": "title",
}
_WIZARD_STEPS: dict[TaskSetupKind, tuple[TaskSetupField, ...]] = {
    "task": ("name", "prompt"),
    "cron": ("name", "schedule", "prompt"),
    "loop": ("name", "interval", "prompt"),
    "webhook_wake": ("name", "template"),
    "webhook_task": ("name", "template", "prompt"),
}
_KIND_TITLES: dict[TaskSetupKind, str] = {
    "task": "Avvia lavoro ora",
    "cron": "Programma a orario",
    "loop": "Ripeti ogni N min",
    "webhook_wake": "Webhook -> messaggio in chat",
    "webhook_task": "Webhook -> lavoro separato",
}
_KIND_OUTCOMES: dict[TaskSetupKind, str] = {
    "task": "Cosa succede: Ductor avvia un lavoro separato adesso; il risultato torna qui.",
    "cron": "Cosa succede: Ductor salva un messaggio e lo invia agli orari scelti.",
    "loop": "Cosa succede: Ductor ripete un messaggio in questa chat/topic ogni intervallo.",
    "webhook_wake": "Cosa succede: un webhook HTTP fa scrivere a Ductor un messaggio in questa chat/topic.",
    "webhook_task": "Cosa succede: un webhook HTTP avvia un lavoro separato; il risultato torna qui.",
}
_FIELD_LABELS: dict[TaskSetupField, str] = {
    "name": "Nome",
    "schedule": "Orario",
    "interval": "Intervallo",
    "template": "Modello",
    "prompt": "Messaggio",
}
_FIELD_LABEL_OVERRIDES: dict[TaskSetupKind, dict[TaskSetupField, str]] = {
    "task": {"prompt": "Messaggio per il lavoro separato"},
    "cron": {"prompt": "Messaggio programmato"},
    "loop": {"prompt": "Messaggio da ripetere"},
    "webhook_wake": {"template": "Messaggio webhook in chat"},
    "webhook_task": {
        "template": "Messaggio con dati webhook",
        "prompt": "Istruzioni del lavoro separato",
    },
}
_FIELD_INSTRUCTIONS: dict[TaskSetupField, str] = {
    "name": "Manda un nome corto, cosi lo riconosci dopo.",
    "schedule": "Manda una regola oraria tipo cron. Esempio: `0 9 * * 1-5`.",
    "interval": "Manda ogni quanti minuti deve ripetersi. Esempio: `30`.",
    "template": "Puoi usare campi JSON come `{{action}}`; se manca un campo comparira `{{?field}}`.",
    "prompt": "Manda il testo esatto che Ductor deve inviare.",
}

_FIELD_INSTRUCTION_OVERRIDES: dict[TaskSetupKind, dict[TaskSetupField, str]] = {
    "task": {
        "prompt": (
            "Questo e il messaggio che Ductor manda a un nuovo lavoro separato adesso. "
            "Non continua la chat attuale."
        ),
    },
    "cron": {
        "prompt": "Questo e il messaggio che Ductor mandera ogni volta che scatta l'orario.",
    },
    "loop": {
        "prompt": "Questo e il messaggio che Ductor rimandera in questa chat/topic a ogni intervallo.",
    },
    "webhook_wake": {
        "template": (
            "Questo e il messaggio scritto in chat quando arriva il webhook. "
            "Puoi usare campi JSON come `{{action}}`; se manca un campo comparira `{{?field}}`."
        ),
    },
    "webhook_task": {
        "template": (
            "Questo testo riassume i dati ricevuti dal webhook per il lavoro separato. "
            "Puoi usare campi JSON come `{{pull_request}}`."
        ),
        "prompt": "Spiega cosa deve fare il lavoro separato con i dati del webhook. Il risultato torna qui.",
    },
}
_FIELD_EXAMPLES: dict[TaskSetupKind, dict[TaskSetupField, str]] = {
    "task": {"name": "Audit wizard frontend", "prompt": "Controlla il flusso wizard e dimmi i rischi."},
    "cron": {
        "name": "Report mattina",
        "schedule": "0 9 * * 1-5",
        "prompt": "Genera il riepilogo giornaliero e manda i problemi trovati.",
    },
    "loop": {
        "name": "Controllo lavori",
        "interval": "30",
        "prompt": "Controlla i lavori attivi e avvisami solo se serve intervenire.",
    },
    "webhook_wake": {
        "name": "GitHub PR",
        "template": "GitHub PR {{action}}: {{pull_request}}",
    },
    "webhook_task": {
        "name": "Review PR GitHub",
        "template": "Review PR {{pull_request}} da {{repository}}",
        "prompt": "Controlla il payload, fai la review e manda risultati brevi.",
    },
}


@dataclass(frozen=True, slots=True)
class ParsedTaskSetup:
    name: str
    prompt: str = ""
    schedule: str = ""
    template: str = ""
    timezone: str = ""
    interval_minutes: int | None = None
    ack_token: str = ""
    quiet_start: int | None = None
    quiet_end: int | None = None


@dataclass(slots=True)
class TaskSetupWizard:
    """Mutable Telegram setup wizard state for one chat/topic."""

    kind: TaskSetupKind
    step_index: int = 0
    fields: dict[str, str] = field(default_factory=dict)


def wizard_prompt(wizard: TaskSetupWizard) -> str:
    """Return the prompt for the current wizard step."""
    steps = _WIZARD_STEPS[wizard.kind]
    current = steps[min(wizard.step_index, len(steps) - 1)]
    label = _field_label(wizard.kind, current)
    example = _FIELD_EXAMPLES[wizard.kind].get(current, "")
    collected = _wizard_collected_lines(wizard)
    final_hint = (
        "Rispondi con questo valore, oppure incolla tutto il modulo. Manda `/cancel` per annullare."
        if wizard.step_index == 0
        else "Rispondi solo con questo valore. Manda `/cancel` per annullare."
    )
    return fmt(
        f"**{_KIND_TITLES[wizard.kind]}**",
        _KIND_OUTCOMES[wizard.kind],
        f"Passo {wizard.step_index + 1} di {len(steps)}: **{label}**",
        _field_instruction(wizard.kind, current),
        f"Esempio: `{example}`" if example else "",
        collected,
        SEP,
        final_hint,
    )


def _field_label(kind: TaskSetupKind, field_name: TaskSetupField) -> str:
    return _FIELD_LABEL_OVERRIDES.get(kind, {}).get(field_name, _FIELD_LABELS[field_name])


def _field_instruction(kind: TaskSetupKind, field_name: TaskSetupField) -> str:
    return _FIELD_INSTRUCTION_OVERRIDES.get(kind, {}).get(field_name, _FIELD_INSTRUCTIONS[field_name])


def apply_wizard_answer(wizard: TaskSetupWizard, text: str) -> ParsedTaskSetup | None:
    """Store one wizard answer and return ParsedTaskSetup when complete."""
    steps = _WIZARD_STEPS[wizard.kind]
    if wizard.step_index == 0:
        parsed = _parse_complete_wizard_answer(wizard.kind, text)
        if parsed is not None:
            wizard.fields.update(_fields_from_parsed(wizard.kind, parsed))
            wizard.step_index = len(steps)
            return parsed
    if wizard.step_index >= len(steps):
        return _parsed_from_wizard(wizard)
    current = steps[wizard.step_index]
    wizard.fields[current] = _normalize_wizard_answer(wizard.kind, current, text)
    wizard.step_index += 1
    if wizard.step_index < len(steps):
        return None
    return _parsed_from_wizard(wizard)


def _parse_complete_wizard_answer(kind: TaskSetupKind, text: str) -> ParsedTaskSetup | None:
    if _looks_like_complete_key_value_setup(kind, text) or _looks_like_pipe_shortcut(kind, text):
        return parse_setup_message(kind, text)
    return None


def _looks_like_complete_key_value_setup(kind: TaskSetupKind, text: str) -> bool:
    fields = _parse_key_values(text)
    if not fields:
        return False
    available: set[TaskSetupField] = set()
    if fields.get("name") or fields.get("title"):
        available.add("name")
    if fields.get("schedule"):
        available.add("schedule")
    if fields.get("interval") or fields.get("interval_minutes"):
        available.add("interval")
    if fields.get("template"):
        available.add("template")
    if fields.get("prompt"):
        available.add("prompt")
    return set(_WIZARD_STEPS[kind]).issubset(available)


def _looks_like_pipe_shortcut(kind: TaskSetupKind, text: str) -> bool:
    if "|" not in text:
        return False
    parts = [part.strip() for part in text.split("|")]
    required = len(_WIZARD_STEPS[kind])
    return len(parts) >= required and all(parts[index] for index in range(required))


def _fields_from_parsed(kind: TaskSetupKind, parsed: ParsedTaskSetup) -> dict[str, str]:
    fields: dict[str, str] = {"name": parsed.name}
    if "schedule" in _WIZARD_STEPS[kind]:
        fields["schedule"] = parsed.schedule
    if "interval" in _WIZARD_STEPS[kind] and parsed.interval_minutes is not None:
        fields["interval"] = str(parsed.interval_minutes)
    if "template" in _WIZARD_STEPS[kind]:
        fields["template"] = parsed.template
    if "prompt" in _WIZARD_STEPS[kind]:
        fields["prompt"] = parsed.prompt
    return fields


def _wizard_collected_lines(wizard: TaskSetupWizard) -> str:
    if not wizard.fields:
        return ""
    lines = ["Gia raccolto:"]
    for step in _WIZARD_STEPS[wizard.kind]:
        value = wizard.fields.get(step)
        if value:
            lines.append(f"- {_field_label(wizard.kind, step)}: `{value}`")
    return "\n".join(lines)


def _normalize_wizard_answer(
    kind: TaskSetupKind,
    field_name: TaskSetupField,
    text: str,
) -> str:
    value = text.strip()
    if not value:
        msg = f"{_field_label(kind, field_name)} non puo essere vuoto."
        raise ValueError(msg)
    if field_name == "interval":
        minutes = _parse_interval(value)
        if minutes is None:
            msg = "L'intervallo deve essere un numero di minuti."
            raise ValueError(msg)
        return str(minutes)
    return value


def _parsed_from_wizard(wizard: TaskSetupWizard) -> ParsedTaskSetup:
    fields = dict(wizard.fields)
    if "interval" in fields:
        fields["interval_minutes"] = fields["interval"]
    parsed = ParsedTaskSetup(
        name=fields.get("name", "").strip(),
        prompt=fields.get("prompt", "").strip(),
        schedule=fields.get("schedule", "").strip(),
        template=fields.get("template", "").strip(),
        interval_minutes=_parse_interval(fields.get("interval_minutes", "")),
    )
    _validate(wizard.kind, parsed)
    return parsed


def setup_prompt(kind: TaskSetupKind) -> str:
    """Return the Telegram instructions for one setup flow."""
    examples = {
        "task": fmt(
            "**Avvia lavoro ora**",
            "Ductor avvia un lavoro separato adesso. Non continua la chat attuale.",
            "Il messaggio e il testo esatto che Ductor manda a quel lavoro.",
            "Manda un messaggio in questo formato:",
            "`Nome: Audit wizard frontend`",
            "`Messaggio: Controlla il flusso wizard e dimmi i rischi.`",
            SEP,
            "Scorciatoia: `Audit wizard frontend | Controlla il flusso wizard e dimmi i rischi.`",
        ),
        "cron": fmt(
            "**Programma a orario**",
            "Ductor invia lo stesso messaggio agli orari scelti. Ogni esecuzione e separata.",
            "Il risultato torna in questa chat/topic.",
            "Manda un messaggio in questo formato:",
            "`Nome: Report mattina`",
            "`Orario: 0 9 * * 1-5`",
            "`Messaggio: Genera il riepilogo giornaliero e manda i problemi trovati.`",
            "`Fuso orario: Europe/Rome` opzionale",
            SEP,
            "Scorciatoia: `Report mattina | 0 9 * * 1-5 | Genera il report.`",
        ),
        "loop": fmt(
            "**Ripeti ogni N min**",
            "Ductor rimanda un messaggio in questa chat/topic ogni N minuti.",
            "Usalo per controlli periodici, non per continuare subito la chat attuale.",
            "Manda un messaggio in questo formato:",
            "`Nome: Controllo lavori`",
            "`Intervallo: 30`",
            "`Messaggio: Controlla i lavori attivi e avvisami solo se serve intervenire.`",
            "`Ack: HEARTBEAT_OK` opzionale",
            "`Ore silenziose: 21-8` opzionale",
            SEP,
            "Scorciatoia: `Controllo lavori | 30 | Controlla i lavori attivi e avvisami solo se serve intervenire.`",
        ),
        "webhook_wake": fmt(
            "**Webhook -> messaggio in chat**",
            "Un evento HTTP esterno fa scrivere a Ductor un messaggio in questa chat/topic.",
            "Usalo quando il webhook deve svegliare questa chat, non aprire un lavoro separato.",
            "Manda un messaggio in questo formato:",
            "`Nome: GitHub PR`",
            "`Modello: GitHub PR {{action}}: {{pull_request}}`",
            SEP,
            "Scorciatoia: `GitHub PR | GitHub PR {{action}}: {{pull_request}}`",
        ),
        "webhook_task": fmt(
            "**Webhook -> lavoro separato**",
            "Un evento HTTP esterno avvia un lavoro separato; il risultato torna qui.",
            "Il modello riassume i dati ricevuti; il messaggio dice cosa farci.",
            "Manda un messaggio in questo formato:",
            "`Nome: Review PR GitHub`",
            "`Modello: Review PR {{pull_request}} da {{repository}}`",
            "`Messaggio: Controlla il payload, fai la review e manda risultati brevi.`",
            SEP,
            "Scorciatoia: `Review PR GitHub | Review PR {{pull_request}} | Controlla e manda risultati brevi.`",
        ),
    }
    return fmt(examples[kind], SEP, "Manda `/cancel` per annullare.")


def parse_setup_message(kind: TaskSetupKind, text: str) -> ParsedTaskSetup:
    """Parse one Telegram setup message into structured fields."""
    fields = _parse_key_values(text)
    if not fields:
        fields = _parse_pipe_shortcut(kind, text)

    name = fields.get("name") or fields.get("title") or ""
    prompt = fields.get("prompt", "")
    schedule = fields.get("schedule", "")
    template = fields.get("template", "")
    timezone = fields.get("timezone", "")
    interval_minutes = _parse_interval(fields.get("interval") or fields.get("interval_minutes") or "")
    ack_token = fields.get("ack") or fields.get("ack_token") or ""
    quiet_start, quiet_end = _parse_quiet_hours(fields)

    parsed = ParsedTaskSetup(
        name=name.strip(),
        prompt=prompt.strip(),
        schedule=schedule.strip(),
        template=template.strip(),
        timezone=timezone.strip(),
        interval_minutes=interval_minutes,
        ack_token=ack_token.strip(),
        quiet_start=quiet_start,
        quiet_end=quiet_end,
    )
    _validate(kind, parsed)
    return parsed


def create_from_setup(  # noqa: PLR0913
    orch: Orchestrator,
    key: SessionKey,
    kind: TaskSetupKind,
    parsed: ParsedTaskSetup,
    *,
    message_id: int,
    parent_agent: str,
) -> str:
    """Create the requested task/trigger and return a user-facing summary."""
    if kind == "task":
        return _create_task(orch, key, parsed, message_id=message_id, parent_agent=parent_agent)
    if kind == "cron":
        return _create_cron(orch, key, parsed)
    if kind == "loop":
        return _create_loop(orch, key, parsed)
    if kind == "webhook_wake":
        return _create_webhook_wake(orch, parsed)
    return _create_webhook_task(orch, key, parsed)


def _parse_key_values(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    current: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        match = _KEY_RE.match(line)
        key = _normalize_key(match.group(1)) if match else ""
        if match and key in _ALLOWED_KEYS:
            current = key
            fields[current] = match.group(2).strip()
            continue
        if current is not None:
            fields[current] = f"{fields[current]}\n{line}".strip()
    return fields


def _normalize_key(value: str) -> str:
    key = re.sub(r"[ -]+", "_", value.strip().lower())
    return _KEY_ALIASES.get(key, key)


def _parse_pipe_shortcut(kind: TaskSetupKind, text: str) -> dict[str, str]:
    parts = [part.strip() for part in text.split("|")]
    if kind == "task" and len(parts) >= 2:
        return {"name": parts[0], "prompt": " | ".join(parts[1:])}
    if kind == "cron" and len(parts) >= 3:
        return {"name": parts[0], "schedule": parts[1], "prompt": " | ".join(parts[2:])}
    if kind == "loop" and len(parts) >= 3:
        return {"name": parts[0], "interval": parts[1], "prompt": " | ".join(parts[2:])}
    if kind == "webhook_wake" and len(parts) >= 2:
        return {"name": parts[0], "template": " | ".join(parts[1:])}
    if kind == "webhook_task" and len(parts) >= 3:
        return {"name": parts[0], "template": parts[1], "prompt": " | ".join(parts[2:])}
    return {}


def _parse_interval(value: str) -> int | None:
    if not value.strip():
        return None
    match = re.search(r"\d+", value)
    if match is None:
        msg = "L'intervallo deve essere un numero di minuti."
        raise ValueError(msg)
    minutes = int(match.group(0))
    if minutes < 1:
        msg = "L'intervallo deve essere almeno 1 minuto."
        raise ValueError(msg)
    return minutes


def _parse_quiet_hours(fields: dict[str, str]) -> tuple[int | None, int | None]:
    quiet_hours = fields.get("quiet_hours", "").strip()
    if quiet_hours:
        parts = re.findall(r"\d{1,2}", quiet_hours)
        if len(parts) != 2:
            msg = "Ore silenziose deve essere tipo `21-8`."
            raise ValueError(msg)
        return _parse_hour(parts[0], "Ora inizio silenzio"), _parse_hour(parts[1], "Ora fine silenzio")

    quiet_start = fields.get("quiet_start", "").strip()
    quiet_end = fields.get("quiet_end", "").strip()
    if quiet_start or quiet_end:
        if not quiet_start or not quiet_end:
            msg = "Inizio e fine ore silenziose vanno indicati insieme."
            raise ValueError(msg)
        return _parse_hour(quiet_start, "Ora inizio silenzio"), _parse_hour(quiet_end, "Ora fine silenzio")
    return None, None


def _parse_hour(value: str, label: str) -> int:
    match = re.search(r"\d{1,2}", value)
    if match is None:
        msg = f"{label} deve essere un'ora da 0 a 23."
        raise ValueError(msg)
    hour = int(match.group(0))
    if hour > 23:
        msg = f"{label} deve essere un'ora da 0 a 23."
        raise ValueError(msg)
    return hour


def _validate(kind: TaskSetupKind, parsed: ParsedTaskSetup) -> None:
    missing: list[str] = []
    if not parsed.name:
        missing.append(_field_label(kind, "name"))
    if kind in {"task", "cron", "loop", "webhook_task"} and not parsed.prompt:
        missing.append(_field_label(kind, "prompt"))
    if kind == "cron" and not parsed.schedule:
        missing.append(_field_label(kind, "schedule"))
    if kind == "loop" and parsed.interval_minutes is None:
        missing.append(_field_label(kind, "interval"))
    if kind in {"webhook_wake", "webhook_task"} and not parsed.template:
        missing.append(_field_label(kind, "template"))
    if missing:
        msg = "Campi mancanti: " + ", ".join(missing)
        raise ValueError(msg)


def _create_task(
    orch: Orchestrator,
    key: SessionKey,
    parsed: ParsedTaskSetup,
    *,
    message_id: int,
    parent_agent: str,
) -> str:
    hub = orch.task_hub
    if hub is None:
        return "Sistema lavori disattivato."
    active = orch._sessions.peek_active(key)
    task_id = hub.submit(
        TaskSubmit(
            chat_id=key.chat_id,
            prompt=parsed.prompt,
            message_id=message_id,
            thread_id=key.topic_id,
            parent_agent=parent_agent,
            name=parsed.name,
            priority="background",
            scope_id=active.scope_id if active is not None else "",
            repo_path=active.repo_path if active is not None and active.repo_path else "",
            repo_id=active.repo_id if active is not None else "",
            provider_session_id=active.session_id if active is not None else "",
        )
    )
    return fmt(
        "**Lavoro separato creato**",
        SEP,
        f"Nome: `{parsed.name}`",
        f"ID lavoro: `{task_id}`",
        "Avvio: manuale/adesso",
        "Consegna: questa chat/topic Telegram",
    )


def _create_cron(orch: Orchestrator, key: SessionKey, parsed: ParsedTaskSetup) -> str:
    existing = {job.id for job in orch._cron_manager.list_jobs()} | _cron_task_names(orch)
    job_id = _unique_id("tg-cron", parsed.name, existing)
    folder = create_cron_task(orch.paths, job_id, parsed.name, parsed.prompt)
    job = CronJob(
        id=job_id,
        title=parsed.name,
        description=parsed.prompt,
        schedule=parsed.schedule,
        task_folder=folder.name,
        agent_instruction=_DEFAULT_CRON_INSTRUCTION,
        timezone=parsed.timezone,
        chat_id=key.chat_id,
        topic_id=key.topic_id,
        transport=key.transport,
    )
    orch._cron_manager.add_job(job)
    _request_cron_reschedule(orch)
    return fmt(
        "**Programmazione creata**",
        SEP,
        f"Nome: `{parsed.name}`",
        f"ID programmazione: `{job_id}`",
        f"Orario: `{parsed.schedule}`",
        f"Fuso orario: `{parsed.timezone or orch.config.user_timezone or 'default sistema'}`",
        f"Area lavoro: `cron_tasks/{folder.name}`",
        "Consegna: questa chat/topic Telegram",
    )


def _create_loop(orch: Orchestrator, key: SessionKey, parsed: ParsedTaskSetup) -> str:
    if parsed.interval_minutes is None:
        msg = "Interval is required."
        raise ValueError(msg)

    hb = orch.config.heartbeat.model_copy(deep=True)
    targets = [
        target
        for target in hb.group_targets
        if target.chat_id is not None and (target.chat_id, target.topic_id) != key.lock_key
    ]
    target = HeartbeatTarget(
        enabled=True,
        chat_id=key.chat_id,
        topic_id=key.topic_id,
        prompt=build_loop_auto_reply_prompt(
            parsed.prompt,
            ack_token=parsed.ack_token or hb.ack_token,
        ),
        ack_token=parsed.ack_token or hb.ack_token,
        interval_minutes=parsed.interval_minutes,
        quiet_start=parsed.quiet_start,
        quiet_end=parsed.quiet_end,
    )
    targets.append(target)
    hb = hb.model_copy(update={"enabled": True, "targets_only": True, "group_targets": targets})
    orch.config.heartbeat = hb
    update_config_file(orch.paths.config_path, heartbeat=hb.model_dump(mode="json"))

    quiet = (
        f"{parsed.quiet_start}-{parsed.quiet_end}"
        if parsed.quiet_start is not None and parsed.quiet_end is not None
        else f"{hb.quiet_start}-{hb.quiet_end}"
    )
    return fmt(
        "**Ripetizione creata**",
        SEP,
        f"Nome: `{parsed.name}`",
        f"Intervallo: `{parsed.interval_minutes} minuti`",
        f"Destinazione: `{key.chat_id}`" + (f" topic `{key.topic_id}`" if key.topic_id is not None else ""),
        f"Ore silenziose: `{quiet}`",
        "Modo: `target-only heartbeat`",
        "Config: `heartbeat.enabled = true`",
        "Consegna: questa chat/topic Telegram",
    )


def _create_webhook_wake(orch: Orchestrator, parsed: ParsedTaskSetup) -> str:
    hook = _create_webhook_entry(orch, parsed, mode="wake", task_folder=None)
    return _format_webhook_created(orch, hook, trigger_type="webhook messaggio in chat")


def _create_webhook_task(orch: Orchestrator, key: SessionKey, parsed: ParsedTaskSetup) -> str:
    task_id = _unique_id("tg-hook-task", parsed.name, _cron_task_names(orch))
    folder = create_cron_task(orch.paths, task_id, parsed.name, parsed.prompt)
    hook = _create_webhook_entry(orch, parsed, mode="cron_task", task_folder=folder.name, key=key)
    return _format_webhook_created(
        orch,
        hook,
        trigger_type="webhook lavoro separato",
        extra=f"Area lavoro: `cron_tasks/{folder.name}`",
    )


def _create_webhook_entry(
    orch: Orchestrator,
    parsed: ParsedTaskSetup,
    *,
    mode: str,
    task_folder: str | None,
    key: SessionKey | None = None,
) -> WebhookEntry:
    hook_id = _unique_id(
        f"tg-{mode.replace('_', '-')}",
        parsed.name,
        {h.id for h in orch._webhook_manager.list_hooks()},
    )
    hook = WebhookEntry(
        id=hook_id,
        title=parsed.name,
        description=parsed.prompt or parsed.template,
        mode=mode,
        prompt_template=(
            build_webhook_wake_auto_reply_template(parsed.template)
            if mode == "wake"
            else build_webhook_task_auto_reply_template(parsed.template, parsed.prompt)
        ),
        task_folder=task_folder,
        auth_mode="bearer",
        token=secrets.token_urlsafe(32),
        chat_id=key.chat_id if key is not None else 0,
        topic_id=key.topic_id if key is not None else None,
        transport=key.transport if key is not None else "tg",
    )
    orch._webhook_manager.add_hook(hook)
    return hook


def _format_webhook_created(
    orch: Orchestrator,
    hook: WebhookEntry,
    *,
    trigger_type: str,
    extra: str = "",
) -> str:
    cfg = orch.config.webhooks
    base_url = f"http://{cfg.host}:{cfg.port}/hooks/{hook.id}"
    enabled = "attivo" if cfg.enabled else "disattivato in config"
    lines = [
        "**Webhook creato**",
        SEP,
        f"Nome: `{hook.title}`",
        f"ID webhook: `{hook.id}`",
        f"Tipo: `{trigger_type}`",
        f"Endpoint: `{base_url}`",
        f"Auth: `Authorization: Bearer {hook.token}`",
        f"Server webhook: `{enabled}`",
    ]
    if extra:
        lines.append(extra)
    if hook.chat_id:
        lines.append("Consegna: questa chat/topic Telegram")
    lines.append("Payload: oggetto JSON. I campi del modello usano `{{field}}`.")
    return fmt(*lines)


def _request_cron_reschedule(orch: Orchestrator) -> None:
    observer = orch._observers.cron
    if observer is not None:
        observer.request_reschedule()


def _cron_task_names(orch: Orchestrator) -> set[str]:
    if not orch.paths.cron_tasks_dir.is_dir():
        return set()
    return {child.name for child in orch.paths.cron_tasks_dir.iterdir() if child.is_dir()}


def _unique_id(prefix: str, title: str, existing: set[str]) -> str:
    base = _slug(title) or "task"
    root = f"{prefix}-{base}"[:54].strip("-")
    candidate = root
    suffix = 2
    while candidate in existing:
        tail = f"-{suffix}"
        candidate = f"{root[: 64 - len(tail)]}{tail}"
        suffix += 1
    return candidate


def _slug(value: str) -> str:
    slug = value.lower()
    slug = re.sub(r"[^a-z0-9-]", "-", slug)
    slug = re.sub(r"-{2,}", "-", slug)
    return slug.strip("-")
