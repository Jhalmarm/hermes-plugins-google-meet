# MeetHermes

> An improved Google Meet bot plugin for the [Hermes AI Agent](https://github.com/nousresearch/hermes-agent). Joins meetings as a guest, transcribes conversations in real time with speaker identification, and delivers a clean transcript when the meeting ends.

---

## Features

- **Automatic join** — navigates to the meeting, fills in a guest name, silences camera and mic, and clicks the join button in Spanish, English, Portuguese, French, or German
- **Lobby support** — requests admission and waits up to 5 minutes; works with meetings that require host approval
- **Live transcription** — captures captions from Google Meet's DOM via MutationObserver; no audio recording required
- **Speaker identification** — extracts speaker names from the DOM alongside their text
- **Rolling-update deduplication** — Meet sends the same sentence 15–20 times as STT builds it; MeetHermes collapses all intermediate versions into one clean final line
- **Spanish-first** — browser locale set to `es-419` by default; fully configurable per deployment
- **Post-meeting report** — saves `transcript.txt` and `meeting_summary.json`; optionally generates AI meeting notes via Claude API
- **Hermes agent integration** — registers 6 tools and a full CLI
- **Linux server ready** — auto-starts Xvfb when running without a desktop; no manual configuration required

---

## Requirements

| Requirement | Notes |
|-------------|-------|
| Python 3.10+ | |
| Google Chrome | Strongly recommended — avoids headless detection by Google Workspace |
| macOS or Linux | Windows not supported |
| `ANTHROPIC_API_KEY` | Optional — only needed for `meet_summarize` |

---

## Installation

```bash
git clone https://github.com/your-user/meethermes
cd meethermes

python3 -m venv .venv
source .venv/bin/activate

pip install playwright filelock edge-tts anthropic playwright-stealth tomli

# Install browser (uses system Chrome if available, Chromium as fallback)
playwright install chromium
playwright install-deps chromium   # Linux only
```

**Linux / Ubuntu server (headless):**
```bash
sudo apt install -y xvfb libnss3 libatk1.0-0 libatk-bridge2.0-0 \
  libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 \
  libxfixes3 libxrandr2 libgbm1 libasound2
```

Xvfb is started automatically by the bot — no manual setup needed.

---

## Quick start

```bash
source .venv/bin/activate

# 1. Be inside the meeting first (as the host or a participant)
# 2. Launch the bot
python cli.py join https://meet.google.com/abc-defg-hij

# 3. Admit "Verlina" when the join request appears in your meeting
# 4. Monitor
python cli.py status
python cli.py transcript --last 20

# 5. When the meeting ends the bot stops automatically
#    Or stop it manually:
python cli.py leave

# 6. Read the transcript
python cli.py transcript
```

---

## Configuration

Edit `config.toml` in the plugin directory:

```toml
[meet]
# Display name shown to other participants
guest_name = "Verlina"

# BCP-47 locale for Google Meet's speech-to-text
# Examples: "es-419" (Latin America), "es-ES", "en-US", "pt-BR"
caption_language = "es-419"

# Message posted in the meeting chat when the bot joins
# "DEFAULT" = built-in consent message | "" = silent | any text = custom
consent_message = "Hola, soy la Asistente AI, estaré tomando notas"

# "transcribe" (listen only) or "realtime" (bot can speak via TTS)
default_mode = "transcribe"

# Maximum session duration in seconds (default: 2 hours)
default_duration = 7200
```

**Configuration priority** (highest to lowest):

| Source | Example |
|--------|---------|
| Environment variables | `MEET_GUEST_NAME=Verlina` |
| `~/.hermes/workspace/meetings/config.toml` | User-level override |
| `./config.toml` | This repo (default) |
| Hardcoded defaults | `guest_name = "Hermes"` |

**All environment variables:**

| Variable | Config key | Example |
|----------|------------|---------|
| `MEET_GUEST_NAME` | `guest_name` | `"Verlina"` |
| `MEET_LANG` | `caption_language` | `"es-419"` |
| `MEET_MODE` | `default_mode` | `"transcribe"` |
| `MEET_DURATION` | `default_duration` | `7200` |
| `MEET_CONSENT_MESSAGE` | `consent_message` | `"Hola..."` |

---

## Output files

Every session creates a directory at `~/.hermes/workspace/meetings/meet_TIMESTAMP/`:

| File | Description |
|------|-------------|
| `transcript.txt` | Full transcript, one line per speaker turn with timestamps |
| `status.json` | Real-time bot state: phase, caption count, errors |
| `meeting_summary.json` | Final report: duration, speakers, transcript path |
| `bot.log` | Full subprocess output for debugging |
| `join_failed.png` | Screenshot if the bot could not join (for debugging) |

**Example transcript:**
```
[15:19:46] [Jhalmar Molina]: Ok, ahora sí parece que el idioma está en español.
[15:19:48] [Astrid Sánchez]: Sí, perfecto, ya se escucha bien.
[15:20:07] [Jhalmar Molina]: Listo, vamos a terminar.
```

---

## CLI reference

```
python cli.py join <url>              Join a meeting and start transcribing
python cli.py status                  Show current session status (JSON)
python cli.py transcript              Print the full transcript
python cli.py transcript --last N     Print the last N lines
python cli.py leave                   Stop the bot gracefully
python cli.py say "<text>"            Speak in the meeting (realtime mode only)
python cli.py summarize               Generate AI meeting notes
python cli.py config                  Show current configuration
python cli.py config --set KEY VALUE  Update a config value
python cli.py check                   Verify installation health
python cli.py auth                    Save a Google account session (optional)
```

---

## Hermes agent tools

When installed as a Hermes plugin, the following tools are available to the agent:

| Tool | Description |
|------|-------------|
| `meet_join(url, mode?, guest_name?, consent_message?, caption_language?)` | Join a meeting |
| `meet_status()` | Current session status + transcript progress |
| `meet_transcript(last=N?)` | Read transcript (all lines or last N) |
| `meet_leave()` | Stop the bot |
| `meet_say(text)` | Speak in the meeting (realtime mode only) |
| `meet_summarize()` | Generate AI notes: summary, action items, decisions |

---

## Modes

| Mode | Description | Audio device |
|------|-------------|--------------|
| `transcribe` | Listen and transcribe only | Not required |
| `realtime` | Bot can also speak via TTS | BlackHole (macOS) or PulseAudio/PipeWire (Linux) |

### Realtime mode — TTS engine priority

1. **edge-tts** — free, high quality, Microsoft neural voices
2. **macOS say** — built-in, zero config
3. **espeak-ng** — Linux fallback
4. **pyttsx3** — cross-platform local engine

No OpenAI API key required.

**macOS setup:**
```bash
brew install blackhole-2ch SwitchAudioSource
python cli.py join <url> --mode realtime
```

**Linux setup:**
```bash
sudo apt install pulseaudio-utils  # or pipewire-pulse
python cli.py join <url> --mode realtime
```

---

## How it works

### Joining
The bot navigates to the meeting URL using Playwright with real Google Chrome (`channel="chrome"`). It fills in the guest name, disables camera and microphone, and clicks the join button. If the meeting requires host approval, the bot enters the lobby and waits.

### Caption extraction
Google Meet renders live captions in the DOM. The bot identifies the caption container using a multi-strategy probe (aria-live attributes, known jsname attributes, positional heuristics). It then installs a `MutationObserver` that fires on every caption change and extracts speaker name + text from the DOM tree.

### Deduplication
Meet's STT sends incremental updates — the same sentence arrives 15–20 times as new words are appended. `CaptionDeduplicator` holds a per-speaker buffer and only emits a line when the new text is no longer a continuation of the previous update, or after a 2.5-second silence gap. A 8-second dedup cache prevents the same finalized line from being re-emitted when the DOM observer fires on unrelated changes.

### Bot detection & headed mode
Google Workspace organizations may block headless browsers at the server level. MeetHermes runs Chrome in **headed mode** (visible window) by default:
- **macOS**: Chrome window opens in the background, no interaction needed
- **Linux server**: Xvfb virtual framebuffer is started automatically on `:99`

This approach is indistinguishable from a regular user visiting the meeting URL.

---

## Improvements over the original plugin

| Issue | Original | MeetHermes |
|-------|----------|------------|
| Caption selectors break on UI updates | Hardcoded CSS | Multi-strategy probe + auto-fallback |
| No speaker identification | Plain text wall | `[HH:MM:SS] [Speaker]: text` |
| Same caption written 20+ times | No deduplication | Rolling-update deduplication with case-insensitive matching |
| Spanish UI not supported | English-only selectors | Multi-language join/leave/caption detection |
| Headless blocked by Google Workspace | No workaround | Headed mode + Xvfb on Linux |
| TTS requires OpenAI Realtime | OpenAI only | Free chain: edge-tts → say → espeak-ng |
| Race conditions in transcript writes | No locking | `filelock` on all shared files |
| No post-meeting report | Nothing built-in | `meeting_summary.json` + AI notes |

---

## Project structure

```
meethermes/
├── meet_bot.py          Core Playwright bot
├── process_manager.py   Subprocess lifecycle and IPC
├── transcriber.py       Rolling-update caption deduplicator
├── config.py            Config loader (TOML + env vars)
├── config.toml          Default user-editable configuration
├── tools.py             Hermes agent tool definitions
├── cli.py               Command-line interface
├── audio.py             Virtual audio bridge (realtime mode)
├── tts.py               Text-to-speech chain
├── summarizer.py        Post-meeting AI summarizer (Claude API)
├── __init__.py          Hermes plugin registration
├── plugin.yaml          Plugin metadata
├── install.sh           System dependency installer
├── README.md            This file
└── DEVELOPMENT.md       Architecture, bug tracker, dev guide
```

---

## Contributing

Google Meet updates its DOM structure periodically, which can break caption selectors. Bug reports, selector fixes, and language additions are welcome.

See [DEVELOPMENT.md](DEVELOPMENT.md) for full architecture details, the current bug tracker, and how to run tests locally.

---

## License

MIT
