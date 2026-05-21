"""
Agent-facing tools for the google_meet_v2 plugin.

Tools:
  meet_join       — Join a meeting (transcribe or realtime mode)
  meet_status     — Get bot liveness + transcript progress
  meet_transcript — Read the transcript (optionally last N lines)
  meet_leave      — Leave the current meeting
  meet_say        — Speak text into the meeting (realtime mode only)
  meet_summarize  — Generate structured meeting notes from transcript
"""

from __future__ import annotations

import json
from typing import Optional

import process_manager as pm


def _ok(data: dict) -> str:
    return json.dumps({"ok": True, **data})


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg})


# ── meet_join ──────────────────────────────────────────────────────────────────

def meet_join(
    url: str,
    mode: str = "transcribe",
    guest_name: str = "Hermes",
    auth_state: Optional[str] = None,
    duration: int = 7200,
    headed: bool = False,
    consent_message: str = "DEFAULT",
) -> str:
    """
    Join a Google Meet call and begin transcribing captions.

    Args:
        url:             Google Meet URL (https://meet.google.com/xxx-xxxx-xxx)
        mode:            'transcribe' (listen-only) or 'realtime' (can speak)
        guest_name:      Display name shown in the meeting (visible to all participants)
        auth_state:      Path to saved Google auth JSON (skips lobby for org meetings)
        duration:        Max meeting duration in seconds (default 2h)
        headed:          Run browser visibly for debugging
        consent_message: Chat message sent when admitted to announce bot presence.
                         'DEFAULT' = built-in message. '' or None = silent (no announcement).

    Admission behavior:
        - If the meeting has Quick Access ON: bot joins directly (admission_type='direct')
        - If the meeting has Quick Access OFF: bot waits in lobby up to 5 minutes
          for the organizer to admit it (admission_type='lobby_admitted')
        - If the organizer denies or the meeting ends: bot exits with an error
        - All participants can see the bot in the participant list regardless

    Privacy note:
        The bot sends a consent_message in chat when admitted so participants
        know they are being transcribed. Set consent_message='' to disable this,
        but only do so if participants have already been informed.
    """
    result = pm.start(
        url=url,
        mode=mode,
        guest_name=guest_name,
        auth_state=auth_state,
        duration=duration,
        headed=headed,
        consent_message=consent_message,
    )
    if not result.get("ok"):
        return _err(result.get("error", "Failed to start bot"))
    return _ok({
        "session_id": result["session_id"],
        "pid": result["pid"],
        "out_dir": result["out_dir"],
        "message": (
            "Bot launched. It will join the lobby and wait for admission. "
            "Call meet_status in ~10 seconds to check progress."
        ),
    })


# ── meet_status ────────────────────────────────────────────────────────────────

def meet_status() -> str:
    """
    Get the current meeting bot status.

    Returns:
        running:            bool — is the bot process alive
        bot_phase:          starting | lobby | enabling_captions | in_meeting | done | error
        admission_type:     'direct' (Quick Access / same org) | 'lobby_admitted' (organizer admitted)
        lobby_wait_seconds: how long the bot waited in the lobby before being admitted
        caption_lines:      number of transcript lines captured so far
        caption_strategy:   which DOM selector strategy is active for captions
        error:              error message if phase='error'

    When bot_phase='lobby', the bot is waiting for the meeting organizer to click
    "Admit" in their Google Meet interface. This is normal — poll every 10-15 seconds.
    """
    s = pm.status()
    return json.dumps(s)


# ── meet_transcript ────────────────────────────────────────────────────────────

def meet_transcript(last: Optional[int] = None) -> str:
    """
    Retrieve the meeting transcript.

    Args:
        last: If set, return only the last N lines (useful for polling updates).

    Returns lines in format: [HH:MM:SS] [Speaker Name]: text
    Speaker name is empty for unidentified speakers.
    """
    result = pm.transcript(last=last)
    if not result.get("ok"):
        return _err(result.get("error", "Could not read transcript"))
    return json.dumps(result)


# ── meet_leave ────────────────────────────────────────────────────────────────

def meet_leave() -> str:
    """
    Leave the current meeting and stop the bot.

    The transcript file is preserved at the out_dir path from meet_join.
    Call meet_summarize afterward to generate structured meeting notes.
    """
    result = pm.stop(reason="agent_requested")
    return json.dumps(result)


# ── meet_say ─────────────────────────────────────────────────────────────────

def meet_say(text: str) -> str:
    """
    Speak text into the meeting using TTS.

    Requires the meeting to have been joined with mode='realtime'.
    Uses edge-tts (free) by default, falls back to system TTS.

    Args:
        text: Text to speak aloud in the meeting.
    """
    result = pm.enqueue_say(text)
    if not result.get("ok"):
        return _err(result.get("error", "Could not enqueue speech"))
    return _ok({"enqueued": text})


# ── meet_summarize ─────────────────────────────────────────────────────────────

def meet_summarize(
    api_key: Optional[str] = None,
    model: str = "claude-sonnet-4-6",
) -> str:
    """
    Generate structured meeting notes from the current or most recent transcript.

    Returns a JSON object with:
      - summary: 2-4 sentence overview
      - attendees: list of speaker names
      - action_items: list of action items with owners when mentioned
      - key_decisions: list of key decisions
      - topics: main topics discussed

    Uses Claude API for summarization (install: pip install anthropic).
    Falls back to basic extraction if the SDK is not installed.

    Args:
        api_key: Anthropic API key (defaults to ANTHROPIC_API_KEY env var)
        model:   Claude model to use for summarization
    """
    import os

    # Get transcript from active meeting, or look for the most recent session
    result = pm.transcript()
    if not result.get("ok") or not result.get("lines"):
        # Try to find the most recent transcript
        from pathlib import Path
        meetings_dir = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser() / "workspace" / "meetings"
        transcripts = sorted(meetings_dir.glob("*/transcript.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not transcripts:
            return _err("No transcript found. Join a meeting first with meet_join.")
        text = transcripts[0].read_text(encoding="utf-8")
    else:
        text = "\n".join(result["lines"])

    if not text.strip():
        return _err("Transcript is empty — nothing to summarize yet.")

    from summarizer import summarize_transcript
    notes = summarize_transcript(text, model=model, api_key=api_key)
    return json.dumps({"ok": True, "notes": notes})


# ── Tool registry (for Hermes plugin system) ───────────────────────────────────

TOOLS = {
    "meet_join": meet_join,
    "meet_status": meet_status,
    "meet_transcript": meet_transcript,
    "meet_leave": meet_leave,
    "meet_say": meet_say,
    "meet_summarize": meet_summarize,
}
