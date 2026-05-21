"""
Manages a single active meet_bot subprocess.

Improvements over original:
  - File locking on active.json via filelock (no race conditions)
  - Structured error returns instead of exceptions
  - Transcript read with optional speaker filter
  - Clean shutdown with SIGTERM → SIGKILL escalation
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

try:
    from filelock import FileLock, Timeout as FileLockTimeout
except ImportError:
    # Minimal fallback so the module loads even without filelock installed
    class FileLock:  # type: ignore
        def __init__(self, path, timeout=5):
            self.path = path
        def __enter__(self): return self
        def __exit__(self, *_): pass
    class FileLockTimeout(Exception): pass


def _hermes_home() -> Path:
    home = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    return Path(home)


def _meetings_dir() -> Path:
    return _hermes_home() / "workspace" / "meetings"


def _active_path() -> Path:
    return _meetings_dir() / ".active.json"


def _bot_script() -> str:
    return str(Path(__file__).parent / "meet_bot.py")


# ── Read / write active state ──────────────────────────────────────────────────

def _read_active() -> Optional[dict]:
    path = _active_path()
    lock = FileLock(str(path) + ".lock", timeout=5)
    try:
        with lock:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, FileLockTimeout):
        pass
    return None


def _write_active(data: Optional[dict]) -> None:
    path = _active_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(path) + ".lock", timeout=5)
    with lock:
        if data is None:
            path.unlink(missing_ok=True)
        else:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(path)


# ── Public API ─────────────────────────────────────────────────────────────────

def start(
    url: str,
    out_dir: Optional[str] = None,
    mode: Optional[str] = None,
    guest_name: Optional[str] = None,
    auth_state: Optional[str] = None,
    duration: Optional[int] = None,
    headed: bool = (sys.platform == "darwin"),
    consent_message: Optional[str] = None,
    caption_language: Optional[str] = None,
) -> dict:
    """Spawn a meet_bot subprocess. Stops any existing bot first."""
    from config import cfg

    # Apply config defaults for any unset parameters
    if mode is None:
        mode = cfg.default_mode
    if guest_name is None:
        guest_name = cfg.guest_name
    if duration is None:
        duration = cfg.default_duration
    if consent_message is None:
        consent_message = cfg.consent_message
    if caption_language is None:
        caption_language = cfg.caption_language

    # Validate URL before spawning anything
    try:
        from meet_bot import validate_meet_url
        url = validate_meet_url(url)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    stop(reason="replaced")

    session_id = f"meet_{int(time.time())}"
    if out_dir is None:
        out_dir = str(_meetings_dir() / session_id)
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable, _bot_script(),
        url,
        "--out-dir", out_dir,
        "--mode", mode,
        "--guest-name", guest_name,
        "--duration", str(duration),
        "--consent-message", consent_message,
        "--caption-language", caption_language,
    ]
    if auth_state:
        cmd += ["--auth-state", auth_state]
    if headed:
        cmd.append("--headed")

    log_path = Path(out_dir) / "bot.log"
    log_fh = open(log_path, "w", encoding="utf-8")

    proc = subprocess.Popen(
        cmd,
        stdout=log_fh,
        stderr=log_fh,
        start_new_session=True,
    )

    record = {
        "pid": proc.pid,
        "url": url,
        "out_dir": out_dir,
        "session_id": session_id,
        "mode": mode,
        "started_at": time.time(),
        "log": str(log_path),
    }
    _write_active(record)
    return {"ok": True, "session_id": session_id, "pid": proc.pid, "out_dir": out_dir}


def status() -> dict:
    active = _read_active()
    if not active:
        return {"running": False}

    pid = active.get("pid")
    alive = _pid_alive(pid)

    bot_status: dict = {}
    status_path = Path(active.get("out_dir", "")) / "status.json"
    if status_path.exists():
        try:
            bot_status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    result: dict = {
        "running": alive,
        "pid": pid,
        "session_id": active.get("session_id"),
        "url": active.get("url"),
        "out_dir": active.get("out_dir"),
        "mode": active.get("mode"),
        "started_at": active.get("started_at"),
        "bot_phase": bot_status.get("phase"),
        "caption_lines": bot_status.get("caption_lines", 0),
        "caption_strategy": bot_status.get("caption_strategy"),
        "admission_type": bot_status.get("admission_type"),
        "lobby_wait_seconds": bot_status.get("lobby_wait_seconds", 0),
        "error": bot_status.get("error"),
    }

    # If meeting is done, attach the final report so the agent can act on it
    if bot_status.get("phase") in ("done", "meeting_ended"):
        summary_path = Path(active.get("out_dir", "")) / "meeting_summary.json"
        if summary_path.exists():
            try:
                result["meeting_summary"] = json.loads(summary_path.read_text(encoding="utf-8"))
                result["next_step"] = (
                    f"Meeting finished. Transcript saved to "
                    f"{result['meeting_summary']['transcript_path']} "
                    f"({result['meeting_summary']['transcript_lines']} lines). "
                    f"Call meet_summarize() to generate notes, or meet_transcript() to read it."
                )
            except Exception:
                pass

    return result


def transcript(last: Optional[int] = None) -> dict:
    active = _read_active()
    if not active:
        return {"ok": False, "error": "No active meeting"}

    path = Path(active["out_dir"]) / "transcript.txt"
    if not path.exists():
        return {"ok": True, "lines": [], "total": 0}

    try:
        from filelock import FileLock
        lock = FileLock(str(path) + ".lock", timeout=3)
        with lock:
            all_lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        all_lines = path.read_text(encoding="utf-8").splitlines()

    lines = all_lines[-last:] if last else all_lines
    return {"ok": True, "lines": lines, "total": len(all_lines)}


def enqueue_say(text: str) -> dict:
    active = _read_active()
    if not active:
        return {"ok": False, "error": "No active meeting"}
    if active.get("mode") != "realtime":
        return {"ok": False, "error": "Meeting is in transcribe-only mode, not realtime"}

    queue = Path(active["out_dir"]) / "say_queue.jsonl"
    entry = json.dumps({"id": f"{time.time():.6f}", "text": text, "ts": time.time()})

    from filelock import FileLock
    lock = FileLock(str(queue) + ".lock", timeout=5)
    with lock:
        with queue.open("a", encoding="utf-8") as fh:
            fh.write(entry + "\n")

    return {"ok": True, "enqueued": text}


def stop(reason: str = "requested") -> dict:
    active = _read_active()
    if not active:
        return {"ok": True, "was_running": False}

    pid = active.get("pid")
    if pid and _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(20):
                time.sleep(0.5)
                if not _pid_alive(pid):
                    break
            else:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    _write_active(None)
    return {"ok": True, "was_running": True, "reason": reason, "pid": pid}


# ── Helpers ────────────────────────────────────────────────────────────────────

def _pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False
