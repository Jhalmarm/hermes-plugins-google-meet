"""
Caption processing: deduplication, speaker identification, structured output.

The core problem with Google Meet captions is rolling updates — the same
sentence arrives 15-20 times as STT builds it word by word. This module
collapses those into final, clean lines.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CaptionLine:
    speaker: str
    text: str
    ts: float = field(default_factory=time.time)

    def formatted(self) -> str:
        if self.speaker:
            return f"[{self.speaker}]: {self.text}"
        return self.text


class CaptionDeduplicator:
    """
    Collapses rolling caption updates into finalized lines.

    Google Meet sends incremental updates: "Hello" → "Hello there" →
    "Hello there everyone". We only emit a line when a new speaker starts
    or after a silence gap, indicating the previous line is final.

    Google Meet also displays multiple speakers simultaneously in the DOM,
    so the MutationObserver snapshot includes ALL visible captions on every
    change. We use a per-speaker recently-seen cache to avoid re-emitting
    a line that was finalized but is still visible on screen.
    """

    FINALIZE_GAP_SECONDS = 2.5
    # How long (seconds) a finalized line blocks re-emission of the same text
    DEDUP_WINDOW_SECONDS = 8.0

    def __init__(self) -> None:
        self._speakers: dict[str, _SpeakerBuffer] = {}
        self._finalized: list[CaptionLine] = []
        # {speaker_key: [(normalized_text, timestamp), ...]}
        self._recent: dict[str, list] = {}

    def _is_recently_emitted(self, key: str, text: str) -> bool:
        """True if this exact text was already finalized for this speaker recently."""
        now = time.time()
        normalized = text.strip().lower()
        entries = self._recent.get(key, [])
        # Purge old entries
        entries = [(t, ts) for t, ts in entries if now - ts < self.DEDUP_WINDOW_SECONDS]
        self._recent[key] = entries
        return any(t == normalized for t, _ in entries)

    def _mark_emitted(self, key: str, text: str) -> None:
        normalized = text.strip().lower()
        self._recent.setdefault(key, []).append((normalized, time.time()))

    def ingest(self, speaker: str, text: str) -> list[CaptionLine]:
        """
        Feed a raw caption update. Returns any lines that are now final.
        Speaker can be empty string for unknown speakers.
        """
        text = text.strip()
        if not text:
            return []

        now = time.time()
        key = speaker or "__unknown__"

        # Skip if this exact text was already emitted recently for this speaker
        if self._is_recently_emitted(key, text):
            # Still update last_update so the buffer doesn't finalize prematurely
            if key in self._speakers:
                self._speakers[key].last_update = now
            return []

        if key not in self._speakers:
            self._speakers[key] = _SpeakerBuffer(speaker)

        buf = self._speakers[key]
        newly_final = buf.update(text, now)

        # Check if other speakers have gone silent and should be finalized
        for other_key, other_buf in list(self._speakers.items()):
            if other_key == key:
                continue
            if now - other_buf.last_update > self.FINALIZE_GAP_SECONDS:
                line = other_buf.finalize()
                if line:
                    newly_final.append(line)
                del self._speakers[other_key]

        # Register newly finalized lines in the dedup cache
        for line in newly_final:
            emit_key = line.speaker or "__unknown__"
            self._mark_emitted(emit_key, line.text)

        self._finalized.extend(newly_final)
        return newly_final

    def flush_all(self) -> list[CaptionLine]:
        """Force-finalize all pending buffers (call on meeting end)."""
        result = []
        for buf in self._speakers.values():
            line = buf.finalize()
            if line:
                result.append(line)
        self._speakers.clear()
        self._finalized.extend(result)
        return result

    @property
    def all_lines(self) -> list[CaptionLine]:
        return list(self._finalized)


class _SpeakerBuffer:
    def __init__(self, speaker: str) -> None:
        self.speaker = speaker
        self._current_text = ""
        self.last_update = time.time()
        self._sentence_endings = re.compile(r"[.!?]\s*$")

    def update(self, text: str, now: float) -> list[CaptionLine]:
        self.last_update = now

        if not self._current_text:
            self._current_text = text
            return []

        # Check if one is a continuation of the other (strip trailing punctuation)
        if _is_continuation(self._current_text, text):
            # Keep whichever is longer
            self._current_text = text if len(text) > len(self._current_text) else self._current_text
            return []

        # New text is unrelated — finalize current and start fresh
        finalized = self.finalize()
        self._current_text = text
        return [finalized] if finalized else []

    def finalize(self) -> Optional[CaptionLine]:
        text = self._current_text.strip()
        self._current_text = ""
        if not text:
            return None
        return CaptionLine(speaker=self.speaker, text=text)


def _is_continuation(old: str, new: str) -> bool:
    """True if new is a rolling-update extension of old (Google Meet sends partial sentences)."""
    # Case-insensitive comparison — STT sometimes changes capitalisation mid-sentence
    old_l = old.lower()
    new_l = new.lower()
    if old_l == new_l:
        return True
    old_s = old_l.rstrip('.!?,;: ')
    new_s = new_l.rstrip('.!?,;: ')
    if new_l.startswith(old_s) or new_s.startswith(old_s):
        return True
    if old_l.startswith(new_s) or old_s.startswith(new_s):
        return True
    shorter = old_s if len(old_s) <= len(new_s) else new_s
    longer  = new_s if len(old_s) <= len(new_s) else old_s
    if shorter and longer.startswith(shorter[:max(1, len(shorter) - 3)]):
        return True
    return False


def parse_speaker_text(raw: str) -> tuple[str, str]:
    """
    Split a raw caption string like "John: hello there" into (speaker, text).
    Returns ("", raw) if no speaker pattern found.
    """
    # Pattern: "Name: text" — speaker followed by colon
    m = re.match(r"^([A-Za-z][^:]{0,40}):\s+(.+)$", raw, re.DOTALL)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", raw
