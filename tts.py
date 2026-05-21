"""
TTS engine with a free-first fallback chain.

Priority:
  1. edge-tts  — Microsoft TTS, free, high quality, no API key
  2. macOS say  — built-in, zero setup
  3. espeak-ng  — Linux fallback
  4. pyttsx3    — cross-platform local engine
  5. Raises RuntimeError if nothing is available

All engines write a WAV or MP3 to a temp file and return its path.
The caller is responsible for playing + deleting the file.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional


DEFAULT_VOICE_EDGE = "en-US-AriaNeural"


async def _edge_tts_generate(text: str, voice: str, output_path: str) -> None:
    import edge_tts
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(output_path)


def speak_to_file(
    text: str,
    voice: Optional[str] = None,
    output_path: Optional[str] = None,
) -> str:
    """
    Generate TTS audio for `text`. Returns path to the audio file.
    Caller must delete the file when done.
    """
    if not output_path:
        suffix = ".mp3"
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        output_path = tmp.name
        tmp.close()

    # --- Strategy 1: edge-tts (free, high quality) ---
    try:
        import edge_tts  # noqa: F401
        asyncio.run(_edge_tts_generate(text, voice or DEFAULT_VOICE_EDGE, output_path))
        return output_path
    except ImportError:
        pass
    except Exception:
        pass

    # --- Strategy 2: macOS say command ---
    if sys.platform == "darwin" and shutil.which("say"):
        # say writes AIFF; convert to WAV for compatibility
        aiff_path = output_path.replace(".mp3", ".aiff")
        try:
            subprocess.run(
                ["say", "-o", aiff_path, "--data-format=LEI16@44100", text],
                check=True, capture_output=True,
            )
            # Convert to mp3 with ffmpeg if available, else use aiff directly
            if shutil.which("ffmpeg"):
                subprocess.run(
                    ["ffmpeg", "-y", "-i", aiff_path, output_path],
                    check=True, capture_output=True,
                )
                Path(aiff_path).unlink(missing_ok=True)
            else:
                output_path = aiff_path
            return output_path
        except subprocess.CalledProcessError:
            pass

    # --- Strategy 3: espeak-ng (Linux) ---
    if shutil.which("espeak-ng"):
        wav_path = output_path.replace(".mp3", ".wav")
        try:
            subprocess.run(
                ["espeak-ng", "-w", wav_path, text],
                check=True, capture_output=True,
            )
            return wav_path
        except subprocess.CalledProcessError:
            pass

    # --- Strategy 4: pyttsx3 ---
    try:
        import pyttsx3
        wav_path = output_path.replace(".mp3", ".wav")
        engine = pyttsx3.init()
        engine.save_to_file(text, wav_path)
        engine.runAndWait()
        return wav_path
    except (ImportError, Exception):
        pass

    raise RuntimeError(
        "No TTS engine available. Install edge-tts: pip install edge-tts\n"
        "Or on macOS, 'say' should be built-in.\n"
        "Or on Linux, install espeak-ng: sudo apt install espeak-ng"
    )


def detect_available_engine() -> str:
    """Return name of the first available TTS engine."""
    try:
        import edge_tts  # noqa: F401
        return "edge-tts"
    except ImportError:
        pass
    if sys.platform == "darwin" and shutil.which("say"):
        return "say (macOS)"
    if shutil.which("espeak-ng"):
        return "espeak-ng"
    try:
        import pyttsx3  # noqa: F401
        return "pyttsx3"
    except ImportError:
        pass
    return "none"
