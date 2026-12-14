"""ValuCast-owned LLM scouting writer. Consumes the deterministic repository's
grounding, calls Anthropic to write the read, and runs the ValuCast voice guard.

Offline/CI-safe: returns None when the SDK or API key is absent, so the caller keeps
the deterministic report. ValuCast-owned — no DD prompt / persona / validator.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from scouting.voice import DEBUT_REPORT_PROMPT, SCOUT_REPORT_PROMPT, VOICE_PROMPT, validate_report_text

DEFAULT_MODEL = os.environ.get("VALUCAST_SCOUTING_MODEL", "claude-sonnet-4-6")
SHORT_MODEL = "claude-sonnet-5-5"
# These words double as internal edition names on public Scout cards.
# Keep this publication rule separate from factual validation.
EDITION_WORD = re.compile(r"\b(?:clean|legacy)\b", re.I)
SHORT_INSTRUCTIONS = (
    "Write the scout's summary in three sentences, one paragraph. Aim for 45–60 words. "
    "Give a concrete baseball judgment in the first line. Use no more than two stats. "
    "Leave the reader with a role or a specific question for the next look. "
    "Avoid 'is real', 'the next look', 'calling card' and 'outcome'. "
    "Keep internal role labels in natural lowercase English."
)
SHORT_FIELDS = (
    "name", "player_type", "role", "positions", "age", "team", "throws", "bats",
    "card_display_line", "mlb_appearances", "stat_line_stats", "statcast_groups",
)


def short_writer_input(grounding: dict) -> dict:
    """Limit outbound facts to the card. Local grades, model internals and risk stay private."""
    facts = {k: grounding[k] for k in SHORT_FIELDS if k in grounding}
    if facts.get("player_type") == "prospect":
        detail = grounding.get("peak_projection_detail") or {}
        if detail.get("role_ceiling"):
            facts["role_ceiling"] = detail["role_ceiling"]
        if detail.get("floor"):
            facts["role_floor"] = detail["floor"]
    return facts


def _system_prompt(model: str, *, debut=False) -> str:
    if model == SHORT_MODEL and debut:
        return DEBUT_REPORT_PROMPT
    return SCOUT_REPORT_PROMPT if model == SHORT_MODEL else VOICE_PROMPT


# Fingerprint of the voice prompt, stored on every cache entry: editing VOICE_PROMPT
# busts the cache the same way a model swap does. Before this, prompt edits shipped
# invisibly — every entry whose grounding+model still matched was served verbatim.
def prompt_fingerprint(model: str, *, debut=False) -> str:
    prompt = _system_prompt(model, debut=debut)
    if model == SHORT_MODEL:
        prompt += "\n\n" + SHORT_INSTRUCTIONS + json.dumps(SHORT_FIELDS)
    return hashlib.blake2s(prompt.encode("utf-8"), digest_size=8).hexdigest()


PROMPT_FINGERPRINT = prompt_fingerprint(DEFAULT_MODEL)
MAX_TOKENS = 320
# 3 attempts now that retries carry the guard's rejection reasons (7/5) — a blind
# re-roll repeated the same tell, a corrected retry usually lands on the next try.
MAX_ATTEMPTS = 3
DEFAULT_TIMEOUT_SECONDS = 20.0


def grounding_hash(grounding: dict) -> str:
    """Bind a write-up to the exact facts supplied to the writer, including percentiles."""
    blob = json.dumps(grounding, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.blake2s(blob.encode("utf-8"), digest_size=16).hexdigest()


def build_prompt(grounding: dict) -> str:
    """Source-tagged facts only, so the model can't blend samples or invent texture."""
    return (
        "Write the ValuCast read for this player using only these facts:\n\n"
        + json.dumps(grounding, indent=2, sort_keys=True, default=str)
    )


def default_client():
    """An Anthropic client from ANTHROPIC_API_KEY, or None when the SDK or key is
    absent. Build once per run and pass into generate_report to reuse the connection."""
    try:
        import anthropic  # noqa: PLC0415
    except ImportError:
        return None
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    raw_timeout = os.environ.get("VALUCAST_SCOUTING_LLM_TIMEOUT_SECONDS", "")
    try:
        timeout = max(1.0, float(raw_timeout)) if raw_timeout.strip() else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        timeout = DEFAULT_TIMEOUT_SECONDS
    return anthropic.Anthropic(api_key=key, timeout=timeout)


def _extract_text(response) -> str:
    parts = []
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "".join(parts).strip()


def generate_report(
    grounding: dict,
    *,
    client=None,
    model: str = DEFAULT_MODEL,
    max_attempts: int = MAX_ATTEMPTS,
) -> dict | None:
    """LLM read + voice guard, or None when no client is available (offline / no key).

    `client` is injectable for tests; default lazily builds an Anthropic client from
    ANTHROPIC_API_KEY (returns None if the SDK or key is missing)."""
    client = client if client is not None else default_client()
    if client is None:
        return None
    attempts = max(1, int(max_attempts or 1))
    last: dict | None = None
    debut = model == SHORT_MODEL and bool(grounding.get("mlb_appearances"))
    prompt = (json.dumps(short_writer_input(grounding), sort_keys=True, ensure_ascii=False, default=str)
              if model == SHORT_MODEL else build_prompt(grounding))
    options = {}
    if model == SHORT_MODEL:
        prompt += "\n\n" + SHORT_INSTRUCTIONS
        options["thinking"] = {"type": "between_tools"}
    messages = [{"role": "user", "content": prompt}]
    for _ in range(attempts):
        response = client.messages.create(
            model=model,
            max_tokens=180 if debut else MAX_TOKENS,
            system=_system_prompt(model, debut=debut),
            messages=messages,
            **options,
        )
        text = _extract_text(response)
        guard = validate_report_text(text, grounding)
        if grounding.get("player_type") == "prospect" and EDITION_WORD.search(text or ""):
            guard.update(ok=False, public_label=["Rephrase without the words 'clean' or 'legacy'."])
        # The numeric guard alone can approve a partial sentence or an empty refusal.
        # Older test doubles omit stop_reason. A real non-final stop must fail closed.
        stop = getattr(response, "stop_reason", "end_turn")
        if stop != "end_turn" or not text or not re.search(r"""[.!?]["'”’)]*$""", text):
            guard.update(ok=False, hard_ok=False, completion=["Return a complete, punctuated report."])
        elif model == SHORT_MODEL and (
            len(re.findall(r"[.!?](?=\s|$)", text)) != 3
            or len(text.split()) > 80 or "\n" in text
        ):
            guard.update(ok=False, short_format=["Use three sentences in one paragraph, at most 80 words."])
        last = {
            "text": text,
            "model": model,
            "valid": guard["ok"],
            "hard_ok": guard["hard_ok"],
            "problems": guard,
        }
        if guard["ok"]:
            return last
        # A blind re-roll usually repeats the same tell (7/5 QA: 'the projection sees'
        # failed the same way twice). Tell the model exactly what the guard rejected.
        failures = {
            key: value
            for key, value in guard.items()
            if value and key not in ("ok", "hard_ok")
        }
        if not text:
            # Empty assistant turns are invalid on the Messages API.
            messages = messages[:1]
            continue
        messages = messages[:1] + [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": (
                    "That draft was rejected by the ValuCast style guard: "
                    f"{json.dumps(failures, default=str)}. Rewrite the read fixing every "
                    "listed issue. Any number the guard called unsupported is not in the "
                    "supplied facts — drop it or replace it with a figure that is. Keep "
                    "the same facts, same length limit."
                ),
            },
        ]
    return last
