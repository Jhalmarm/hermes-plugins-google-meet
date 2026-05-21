"""
CLI commands: hermes meet <subcommand>

install   — Install all dependencies (playwright, chromium, edge-tts, blackhole on macOS)
auth      — Launch browser for Google sign-in, save auth state
join      — Join a meeting from the command line
status    — Show bot status
transcript — Print current transcript
say       — Speak text (realtime mode)
leave     — Leave the meeting
summarize — Print meeting notes
check     — Verify all prerequisites
config    — Show or set configuration values
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def register_meet_cli(subparsers) -> None:
    meet = subparsers.add_parser("meet", help="Google Meet integration")
    sub = meet.add_subparsers(dest="meet_cmd")

    sub.add_parser("install", help="Install dependencies")
    sub.add_parser("check", help="Verify prerequisites")

    config_p = sub.add_parser("config", help="Show or set configuration values")
    config_p.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"),
                          help="Set a config value, e.g. --set guest_name 'Mi Bot'")
    config_p.add_argument("--where", action="store_true",
                          help="Show the path of the active config file")

    auth_p = sub.add_parser("auth", help="Sign in to Google")
    auth_p.add_argument("--out", default=None, help="Path to save auth state JSON")

    join_p = sub.add_parser("join", help="Join a meeting")
    join_p.add_argument("url")
    join_p.add_argument("--mode", choices=["transcribe", "realtime"], default="transcribe")
    join_p.add_argument("--name", default=None, help="Override guest_name from config")
    join_p.add_argument("--auth-state", default=None)
    join_p.add_argument("--duration", type=int, default=7200)
    join_p.add_argument("--headed", action="store_true")

    say_p = sub.add_parser("say", help="Speak text in meeting")
    say_p.add_argument("text")

    transcript_p = sub.add_parser("transcript", help="Print transcript")
    transcript_p.add_argument("--last", type=int, default=None)

    sub.add_parser("status", help="Show bot status")
    sub.add_parser("leave", help="Leave meeting")

    summarize_p = sub.add_parser("summarize", help="Summarize transcript")
    summarize_p.add_argument("--model", default="claude-sonnet-4-6")


def meet_command(args) -> int:
    cmd = getattr(args, "meet_cmd", None)
    if not cmd:
        print("Usage: hermes meet <install|check|auth|join|status|transcript|say|leave|summarize>")
        return 1

    if cmd == "install":
        return _cmd_install()
    elif cmd == "check":
        return _cmd_check()
    elif cmd == "auth":
        return _cmd_auth(args)
    elif cmd == "join":
        return _cmd_join(args)
    elif cmd == "status":
        return _cmd_status()
    elif cmd == "transcript":
        return _cmd_transcript(args)
    elif cmd == "say":
        return _cmd_say(args)
    elif cmd == "leave":
        return _cmd_leave()
    elif cmd == "summarize":
        return _cmd_summarize(args)
    elif cmd == "config":
        return _cmd_config(args)
    else:
        print(f"Unknown subcommand: {cmd}")
        return 1


def _cmd_install() -> int:
    import subprocess
    import shutil

    print("Installing google_meet_v2 dependencies...")

    # Python packages
    pkgs = ["playwright", "edge-tts", "filelock"]
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet"] + pkgs, check=True)
    print("  ✓ Python packages installed")

    # Playwright Chromium
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
    print("  ✓ Chromium installed")

    # Platform-specific audio
    if sys.platform == "darwin":
        if not shutil.which("switchaudio-osx"):
            print("  Installing switchaudio-osx for automatic audio routing...")
            subprocess.run(["brew", "install", "switchaudio-osx"], check=False)
        if not shutil.which("ffmpeg"):
            subprocess.run(["brew", "install", "ffmpeg"], check=False)
        print("  ℹ  For realtime mode, also install BlackHole 2ch:")
        print("     brew install blackhole-2ch  (then log out/in)")
    elif sys.platform == "linux":
        if not shutil.which("paplay") and not shutil.which("pw-play"):
            subprocess.run(["sudo", "apt-get", "install", "-y", "pulseaudio-utils"], check=False)

    print("\nDone! Run 'hermes meet check' to verify.")
    return 0


def _cmd_check() -> int:
    import os
    import shutil

    print("Checking google_meet_v2 prerequisites...\n")
    ok = True

    def check(label, condition, fix=""):
        nonlocal ok
        status = "✓" if condition else "✗"
        print(f"  {status}  {label}")
        if not condition:
            ok = False
            if fix:
                print(f"     → {fix}")

    # Playwright
    try:
        import playwright  # noqa: F401
        check("playwright Python package", True)
    except ImportError:
        check("playwright Python package", False, "pip install playwright")

    # Chromium (Playwright installs to different paths per OS)
    pw_cache_dirs = [
        Path.home() / ".cache" / "ms-playwright",           # Linux
        Path.home() / "Library" / "Caches" / "ms-playwright",  # macOS
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright",  # Windows
    ]
    chromium_ok = shutil.which("chromium") or shutil.which("chromium-browser") or any(
        (d / "chromium-1223").exists() or any(d.glob("chromium*")) for d in pw_cache_dirs if d.exists()
    )
    check("Chromium browser", bool(chromium_ok), "python -m playwright install chromium")

    # edge-tts
    try:
        import edge_tts  # noqa: F401
        check("edge-tts (free TTS)", True)
    except ImportError:
        check("edge-tts (free TTS)", False, "pip install edge-tts  ← optional but recommended")

    # filelock
    try:
        import filelock  # noqa: F401
        check("filelock (safe IPC)", True)
    except ImportError:
        check("filelock (safe IPC)", False, "pip install filelock")

    # Platform-specific
    if sys.platform == "darwin":
        import subprocess
        r = subprocess.run(["system_profiler", "SPAudioDataType"], capture_output=True, text=True)
        check("BlackHole 2ch (macOS realtime audio)", "BlackHole" in r.stdout,
              "brew install blackhole-2ch  (required for realtime mode only)")
        check("SwitchAudioSource (auto audio switching)", bool(shutil.which("SwitchAudioSource")),
              "brew install switchaudio-osx  ← optional, avoids manual audio switch")
    elif sys.platform == "linux":
        pulse_ok = shutil.which("pactl") or shutil.which("pw-cli")
        check("PulseAudio or PipeWire", bool(pulse_ok),
              "sudo apt install pulseaudio-utils  (required for realtime mode)")

    print(f"\n{'All checks passed!' if ok else 'Some checks failed — see fixes above.'}")
    return 0 if ok else 1


def _cmd_auth(args) -> int:
    """Launch a browser for Google sign-in and save the auth state."""
    from playwright.sync_api import sync_playwright
    import os

    out_path = args.out or str(
        Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
        / "workspace" / "meetings" / "auth.json"
    )
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)

    print(f"Opening browser for Google sign-in...")
    print(f"Sign in, then close the browser. Auth state will be saved to:\n  {out_path}\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto("https://accounts.google.com/")
        input("Press Enter after you've signed in and closed the Google account page...")
        ctx.storage_state(path=out_path)
        browser.close()

    print(f"Auth state saved to: {out_path}")
    print(f"Use it with: hermes meet join <url> --auth-state {out_path}")
    return 0


def _cmd_join(args) -> int:
    import process_manager as pm
    result = pm.start(
        url=args.url,
        mode=args.mode,
        guest_name=args.name,      # None → process_manager reads from cfg
        auth_state=args.auth_state,
        duration=args.duration,
        headed=args.headed,
    )
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def _cmd_config(args) -> int:
    """Show current config or set a value in config.toml."""
    from config import cfg, _find_config_files
    plugin_config = _find_config_files()[0]   # plugin-dir config.toml
    user_config   = _find_config_files()[1]   # HERMES_HOME config.toml

    if getattr(args, "where", False):
        print(f"Plugin config:  {plugin_config}  {'(exists)' if plugin_config.exists() else '(missing)'}")
        print(f"User config:    {user_config}  {'(exists)' if user_config.exists() else '(missing)'}")
        return 0

    if getattr(args, "set", None):
        key, value = args.set
        return _config_set(key, value, plugin_config)

    # Show current effective values with their source
    print("Current configuration (effective values):\n")
    fields = [
        ("guest_name",       cfg.guest_name),
        ("consent_message",  cfg.consent_message),
        ("default_mode",     cfg.default_mode),
        ("default_duration", cfg.default_duration),
    ]
    for k, v in fields:
        env_key = {"guest_name": "MEET_GUEST_NAME", "consent_message": "MEET_CONSENT_MESSAGE",
                   "default_mode": "MEET_MODE", "default_duration": "MEET_DURATION"}.get(k, "")
        import os
        source = f"(env: {env_key})" if env_key and os.environ.get(env_key) else "(config.toml)"
        print(f"  {k:<20} = {str(v)!r:<30}  {source}")

    print(f"\nConfig file: {plugin_config}")
    print(f"To change:   python cli.py config --set guest_name 'Mi Asistente'")
    return 0


def _config_set(key: str, value: str, config_path: Path) -> int:
    """Write a single key=value into the [meet] section of config.toml."""
    valid_keys = {"guest_name", "consent_message", "default_mode", "default_duration"}
    if key not in valid_keys:
        print(f"Unknown key: {key!r}")
        print(f"Valid keys: {', '.join(sorted(valid_keys))}")
        return 1

    # Read current file content as text (preserve comments)
    if config_path.exists():
        lines = config_path.read_text(encoding="utf-8").splitlines(keepends=True)
    else:
        lines = ["[meet]\n"]

    # Update or append the key inside [meet] section
    in_meet = False
    key_found = False
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped == "[meet]":
            in_meet = True
        elif stripped.startswith("[") and stripped != "[meet]":
            in_meet = False

        if in_meet and stripped.startswith(f"{key}"):
            # Preserve the comment on the same line if any
            comment = ""
            if "#" in line and not stripped.startswith("#"):
                comment = "  " + line[line.index("#"):].rstrip()
            # Format value
            if key == "default_duration":
                formatted = str(int(value))
            else:
                formatted = f'"{value}"'
            new_lines.append(f"{key} = {formatted}{comment}\n")
            key_found = True
            continue

        new_lines.append(line)

    if not key_found:
        # Append after [meet] header
        final = []
        for line in new_lines:
            final.append(line)
            if line.strip() == "[meet]":
                if key == "default_duration":
                    final.append(f"{key} = {int(value)}\n")
                else:
                    final.append(f'{key} = "{value}"\n')
                key_found = True
        new_lines = final

    config_path.write_text("".join(new_lines), encoding="utf-8")
    print(f"Set {key} = {value!r}  →  {config_path}")
    return 0


def _cmd_status() -> int:
    import process_manager as pm
    s = pm.status()
    print(json.dumps(s, indent=2))
    return 0


def _cmd_transcript(args) -> int:
    import process_manager as pm
    result = pm.transcript(last=args.last)
    if not result.get("ok"):
        print(f"Error: {result.get('error')}", file=sys.stderr)
        return 1
    for line in result["lines"]:
        print(line)
    print(f"\n({result['total']} lines total)")
    return 0


def _cmd_say(args) -> int:
    import process_manager as pm
    result = pm.enqueue_say(args.text)
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def _cmd_leave() -> int:
    import process_manager as pm
    result = pm.stop(reason="cli_requested")
    print(json.dumps(result, indent=2))
    return 0


def _cmd_summarize(args) -> int:
    from tools import meet_summarize
    result = json.loads(meet_summarize(model=args.model))
    if not result.get("ok"):
        print(f"Error: {result.get('error')}", file=sys.stderr)
        return 1
    notes = result["notes"]
    print("\n=== MEETING SUMMARY ===")
    print(notes.get("summary", ""))
    if notes.get("attendees"):
        print(f"\nAttendees: {', '.join(notes['attendees'])}")
    if notes.get("action_items"):
        print("\nAction Items:")
        for item in notes["action_items"]:
            print(f"  • {item}")
    if notes.get("key_decisions"):
        print("\nKey Decisions:")
        for d in notes["key_decisions"]:
            print(f"  • {d}")
    if notes.get("topics"):
        print(f"\nTopics: {', '.join(notes['topics'])}")
    return 0


if __name__ == "__main__":
    import argparse
    import sys

    p = argparse.ArgumentParser(prog="meet", description="Hermes Google Meet CLI")
    sub = p.add_subparsers(dest="meet_cmd")

    sub.add_parser("install", help="Install dependencies")
    sub.add_parser("check", help="Verify prerequisites")

    auth_p = sub.add_parser("auth", help="Sign in to Google")
    auth_p.add_argument("--out", default=None)

    join_p = sub.add_parser("join", help="Join a meeting")
    join_p.add_argument("url")
    join_p.add_argument("--mode", choices=["transcribe", "realtime"], default="transcribe")
    join_p.add_argument("--name", default=None, help="Override guest_name from config")
    join_p.add_argument("--auth-state", default=None)
    join_p.add_argument("--duration", type=int, default=7200)
    join_p.add_argument("--headed", action="store_true")

    say_p = sub.add_parser("say", help="Speak text in meeting")
    say_p.add_argument("text")

    transcript_p = sub.add_parser("transcript", help="Print transcript")
    transcript_p.add_argument("--last", type=int, default=None)

    sub.add_parser("status", help="Show bot status")
    sub.add_parser("leave", help="Leave meeting")

    summarize_p = sub.add_parser("summarize", help="Summarize transcript")
    summarize_p.add_argument("--model", default="claude-sonnet-4-6")

    config_p = sub.add_parser("config", help="Show or set configuration values")
    config_p.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"))
    config_p.add_argument("--where", action="store_true")

    args = p.parse_args()
    if not args.meet_cmd:
        p.print_help()
        sys.exit(0)

    sys.exit(meet_command(args))
