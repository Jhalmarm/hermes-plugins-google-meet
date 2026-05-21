#!/usr/bin/env bash
# One-command setup for google_meet_v2 plugin
# Usage: bash install.sh [--realtime]
set -euo pipefail

REALTIME=0
for arg in "$@"; do
  [[ "$arg" == "--realtime" ]] && REALTIME=1
done

echo "=== google_meet_v2 installer ==="
echo ""

# Python dependencies
echo "Installing Python packages..."
pip install --quiet playwright edge-tts filelock anthropic
python -m playwright install chromium
echo "  ✓ Python packages + Chromium"

# Platform-specific
if [[ "$(uname)" == "Darwin" ]]; then
  if ! command -v brew &>/dev/null; then
    echo "  ⚠ Homebrew not found. Install it from https://brew.sh for audio support."
  else
    brew install switchaudio-osx --quiet 2>/dev/null || true
    echo "  ✓ switchaudio-osx (auto audio switching)"

    if [[ "$REALTIME" == "1" ]]; then
      echo "Installing BlackHole 2ch for realtime audio..."
      brew install blackhole-2ch
      echo "  ✓ BlackHole 2ch — IMPORTANT: log out and log back in for it to register"
    fi

    if ! command -v ffmpeg &>/dev/null; then
      brew install ffmpeg --quiet
      echo "  ✓ ffmpeg"
    fi
  fi

elif [[ "$(uname)" == "Linux" ]]; then
  if ! command -v pactl &>/dev/null && ! command -v pw-cli &>/dev/null; then
    echo "Installing PulseAudio utilities..."
    sudo apt-get install -y pulseaudio-utils espeak-ng 2>/dev/null || \
    sudo dnf install -y pulseaudio-utils espeak-ng 2>/dev/null || \
    echo "  ⚠ Could not auto-install audio tools. For realtime mode install pulseaudio-utils manually."
  fi
fi

echo ""
echo "=== Installation complete ==="
echo ""
echo "Next steps:"
echo "  1. Verify setup:    python cli.py check     (or: hermes meet check)"
echo "  2. Sign in Google:  python cli.py auth      (optional but recommended)"
echo "  3. Join a meeting:  python cli.py join https://meet.google.com/xxx-xxxx-xxx"
echo "  4. Get transcript:  python cli.py transcript"
echo "  5. Get notes:       python cli.py summarize"
echo ""
if [[ "$REALTIME" == "0" ]]; then
  echo "For realtime (speech) mode: bash install.sh --realtime"
fi
