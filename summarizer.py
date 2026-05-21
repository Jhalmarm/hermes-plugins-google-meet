"""
Post-meeting summarization using Claude (via Anthropic SDK).

Generates structured meeting notes: summary, action items, key decisions,
and attendees list — directly from the transcript.

Falls back to a simple regex-based extraction if the API is unavailable.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional


_SYSTEM_PROMPT = """You are an expert meeting assistant.
Given a meeting transcript, produce structured notes in JSON with these keys:
  - summary: 2-4 sentence overview of the meeting
  - attendees: list of speaker names found in the transcript (empty list if unknown)
  - action_items: list of strings, each an action item with owner if mentioned
  - key_decisions: list of strings, each a key decision made
  - topics: list of main topics discussed
Return ONLY valid JSON, no markdown fences."""


def summarize_transcript(
    transcript_text: str,
    model: str = "claude-sonnet-4-6",
    api_key: Optional[str] = None,
) -> dict:
    """
    Summarize a meeting transcript. Returns a structured dict.
    Uses Claude API if available, otherwise falls back to basic extraction.
    """
    if not transcript_text.strip():
        return _empty_summary("Transcript is empty.")

    try:
        import anthropic
        client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        msg = client.messages.create(
            model=model,
            max_tokens=1024,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": transcript_text}],
        )
        import json
        return json.loads(msg.content[0].text)
    except ImportError:
        return _fallback_summary(transcript_text)
    except Exception as e:
        return _fallback_summary(transcript_text, note=str(e))


def summarize_from_file(
    transcript_path: str,
    model: str = "claude-sonnet-4-6",
    api_key: Optional[str] = None,
) -> dict:
    text = Path(transcript_path).read_text(encoding="utf-8")
    return summarize_transcript(text, model=model, api_key=api_key)


def _empty_summary(note: str) -> dict:
    return {
        "summary": note,
        "attendees": [],
        "action_items": [],
        "key_decisions": [],
        "topics": [],
    }


def _fallback_summary(text: str, note: str = "") -> dict:
    """Basic extraction without an LLM."""
    import re

    # Extract speaker names from lines like "[HH:MM:SS] [Name]: text"
    speakers = sorted(set(re.findall(r"\[([^\]]+)\]:", text)))

    # Extract lines that look like action items (contain "will", "should", "action:")
    action_patterns = re.compile(
        r"(?:will|should|must|need to|action:|todo:)[^.\n]{5,80}", re.IGNORECASE
    )
    actions = [m.group().strip() for m in action_patterns.finditer(text)][:10]

    words = len(text.split())
    summary = (
        f"Meeting transcript with {words} words."
        + (f" Note: {note}" if note else "")
        + " (Install anthropic SDK for AI-powered summarization: pip install anthropic)"
    )

    return {
        "summary": summary,
        "attendees": speakers,
        "action_items": actions,
        "key_decisions": [],
        "topics": [],
        "_fallback": True,
    }
