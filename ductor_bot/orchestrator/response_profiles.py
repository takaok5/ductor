"""Response profile presets applied as per-session answer instructions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResponseProfile:
    profile_id: str
    label: str
    description: str
    instruction: str


RESPONSE_PROFILES: dict[str, ResponseProfile] = {
    "concise": ResponseProfile(
        profile_id="concise",
        label="Concise",
        description="Short answers, no repeated closing formula.",
        instruction=(
            "Response profile: concise. Answer directly and briefly. Avoid repeated closing "
            "phrases unless the active project requires an exact final status line. If "
            "verification was run, include only the command/result summary."
        ),
    ),
    "technical": ResponseProfile(
        profile_id="technical",
        label="Technical",
        description="Engineering answer with outcome and verification.",
        instruction=(
            "Response profile: technical. When code or configuration changed, include a "
            "compact verification line naming the commands/results before any mandatory "
            "project final line. If blocked, include `Blocker: <reason>` before any "
            "mandatory project final line. Otherwise keep the ending factual and concise."
        ),
    ),
    "report": ResponseProfile(
        profile_id="report",
        label="Report",
        description="Structured summary for audits and research.",
        instruction=(
            "Response profile: report. Structure the answer as a compact report with outcome, "
            "evidence, risks, and next action when useful. Do not add generic sign-offs."
        ),
    ),
    "decision": ResponseProfile(
        profile_id="decision",
        label="Decision",
        description="Show the exact choice needed from the user.",
        instruction=(
            "Response profile: decision. If user input is needed, include `Scelta richiesta: "
            "<one clear question>` before any mandatory project final line. If no input is "
            "needed, do not invent a choice."
        ),
    ),
}

_PROJECT_PROTOCOL_GUARDRAIL = (
    "Response profile guardrail: these profile instructions are lower priority than "
    "workspace, repository, project, system, and developer instructions already in "
    "context. Never override required language/style rules, approval gates, stop rules, "
    "or mandatory final status lines from the active project."
)


def normalize_response_profile(value: str | None) -> str:
    """Return a known profile id, or an empty string for default/off."""
    profile_id = (value or "").strip().lower()
    if profile_id in {"", "default", "off", "none", "no"}:
        return ""
    return profile_id if profile_id in RESPONSE_PROFILES else ""


def get_response_profile(profile_id: str | None) -> ResponseProfile | None:
    """Return the profile preset for *profile_id*, if enabled."""
    normalized = normalize_response_profile(profile_id)
    return RESPONSE_PROFILES.get(normalized)


def response_profile_instruction(profile_id: str | None) -> str:
    """Return provider instruction text for the selected profile."""
    profile = get_response_profile(profile_id)
    if profile is None:
        return ""
    return f"{_PROJECT_PROTOCOL_GUARDRAIL}\n\n{profile.instruction}"


def response_profile_label(profile_id: str | None) -> str:
    """Return a human-readable label for the selected profile."""
    profile = get_response_profile(profile_id)
    return profile.label if profile is not None else "Default"
