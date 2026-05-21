"""
Virtual audio bridge: routes generated speech into Chrome's microphone.

Linux: PulseAudio (pactl) or PipeWire (pw-cli / pipewire-pulse compat)
macOS: BlackHole 2ch virtual audio device

Key improvement over original:
- PipeWire detection and support
- macOS audio input auto-switching via switchaudio-osx (brew install switchaudio-osx)
  instead of requiring the user to do it manually
- Play audio to virtual device in a non-blocking thread
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional


class AudioBridge:
    """Manages a virtual audio device for bot speech output."""

    def __init__(self) -> None:
        self._platform = _detect_platform()
        self._pa_modules: list[str] = []  # PulseAudio module IDs to unload
        self._original_macos_input: Optional[str] = None
        self.device_name: Optional[str] = None
        self.chrome_flags: list[str] = []

    def setup(self) -> dict:
        """
        Provision the virtual audio device.
        Returns info dict with device_name and status.
        """
        if self._platform == "linux_pulse":
            return self._setup_pulseaudio()
        elif self._platform == "linux_pipewire":
            return self._setup_pipewire()
        elif self._platform == "macos":
            return self._setup_macos()
        else:
            return {"ok": False, "error": f"Unsupported platform: {self._platform}"}

    def teardown(self) -> None:
        """Release virtual audio device resources."""
        if self._platform in ("linux_pulse", "linux_pipewire"):
            for mod_id in reversed(self._pa_modules):
                subprocess.run(["pactl", "unload-module", mod_id], capture_output=True)
            self._pa_modules.clear()

        elif self._platform == "macos":
            if self._original_macos_input and shutil.which("SwitchAudioSource"):
                subprocess.run(
                    ["SwitchAudioSource", "-s", self._original_macos_input, "-t", "input"],
                    capture_output=True,
                )

    def play(self, audio_path: str) -> None:
        """Play an audio file through the virtual device (non-blocking)."""
        t = threading.Thread(target=self._play_sync, args=(audio_path,), daemon=True)
        t.start()

    def _play_sync(self, audio_path: str) -> None:
        if self._platform in ("linux_pulse", "linux_pipewire"):
            device = self.device_name or "hermes_sink.monitor"
            # Try paplay first, then aplay
            if shutil.which("paplay"):
                subprocess.run(["paplay", f"--device={device}", audio_path], capture_output=True)
            elif shutil.which("ffplay"):
                subprocess.run(
                    ["ffplay", "-nodisp", "-autoexit", "-af",
                     f"aresample=44100,pan=stereo|c0=c0|c1=c0", audio_path],
                    capture_output=True,
                )
        elif self._platform == "macos":
            if shutil.which("ffplay"):
                subprocess.run(
                    ["ffplay", "-nodisp", "-autoexit", audio_path],
                    capture_output=True,
                )
            elif shutil.which("afplay"):
                subprocess.run(["afplay", audio_path], capture_output=True)

    def _setup_pulseaudio(self) -> dict:
        try:
            r = subprocess.run(
                ["pactl", "load-module", "module-null-sink",
                 "sink_name=hermes_sink", "sink_properties=device.description=HermesMeetSink"],
                capture_output=True, text=True, check=True,
            )
            self._pa_modules.append(r.stdout.strip())

            r2 = subprocess.run(
                ["pactl", "load-module", "module-virtual-source",
                 "source_name=hermes_mic", "master=hermes_sink.monitor"],
                capture_output=True, text=True, check=True,
            )
            self._pa_modules.append(r2.stdout.strip())

            self.device_name = "hermes_sink"
            self.chrome_flags = ["--use-fake-ui-for-media-stream"]
            return {"ok": True, "device": "hermes_mic", "platform": "pulseaudio"}
        except subprocess.CalledProcessError as e:
            return {"ok": False, "error": e.stderr}

    def _setup_pipewire(self) -> dict:
        # PipeWire exposes a PulseAudio compatibility layer — same commands work
        return self._setup_pulseaudio()

    def _setup_macos(self) -> dict:
        # Verify BlackHole is installed
        r = subprocess.run(
            ["system_profiler", "SPAudioDataType"],
            capture_output=True, text=True,
        )
        if "BlackHole" not in r.stdout:
            return {
                "ok": False,
                "error": (
                    "BlackHole 2ch not found. Install it:\n"
                    "  brew install blackhole-2ch\n"
                    "Then log out and back in so macOS registers the device."
                ),
            }

        # Auto-switch audio input if switchaudio-osx is available
        if shutil.which("SwitchAudioSource"):
            # Save current input for teardown
            r2 = subprocess.run(
                ["SwitchAudioSource", "-c", "-t", "input"],
                capture_output=True, text=True,
            )
            self._original_macos_input = r2.stdout.strip()

            subprocess.run(
                ["SwitchAudioSource", "-s", "BlackHole 2ch", "-t", "input"],
                capture_output=True,
            )
            auto_switched = True
        else:
            auto_switched = False

        self.device_name = "BlackHole 2ch"
        self.chrome_flags = ["--use-fake-ui-for-media-stream"]
        return {
            "ok": True,
            "device": "BlackHole 2ch",
            "auto_switched": auto_switched,
            "manual_note": (
                None if auto_switched else
                "ACTION REQUIRED: Set your Mac's System Settings > Sound > Input to 'BlackHole 2ch'"
            ),
        }


def _detect_platform() -> str:
    if sys.platform != "linux" and sys.platform != "darwin":
        if sys.platform == "linux":
            pass
        return sys.platform

    if sys.platform == "darwin":
        return "macos"

    # Linux: distinguish PipeWire from PulseAudio
    if shutil.which("pw-cli"):
        # PipeWire is running; use pulse compat layer
        return "linux_pipewire"
    if shutil.which("pactl"):
        return "linux_pulse"

    return "linux_unknown"


def chrome_audio_flags(bridge: AudioBridge) -> list[str]:
    """Return Chrome launch flags that route audio through the virtual device."""
    flags = list(bridge.chrome_flags)
    if bridge._platform in ("linux_pulse", "linux_pipewire") and bridge.device_name:
        # Tell Chrome which PulseAudio source to use
        flags.append("--use-fake-device-for-media-stream")
    return flags
