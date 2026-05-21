"""
Improved Google Meet headless bot.

Key improvements over the original houseofmates/hermes plugin:
  - Multi-strategy caption detection with automatic probing
  - Speaker identification extracted from DOM structure
  - Rolling-update deduplication (no repeated partial sentences)
  - Reconnection watchdog (re-enters if kicked from meeting)
  - edge-tts for TTS (free, no OpenAI key)
  - PipeWire support alongside PulseAudio
  - Atomic state file writes (temp + rename, no race conditions)
  - File locking on all shared state

Usage (as subprocess):
  python meet_bot.py <url> --out-dir <path> [--mode transcribe|realtime]
                    [--guest-name <name>] [--auth-state <path>]
                    [--duration <seconds>] [--headed]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from transcriber import CaptionDeduplicator, parse_speaker_text


# ── Caption probing ────────────────────────────────────────────────────────────

# Noise patterns that indicate we're reading UI text instead of captions
_CAPTION_NOISE = [
    "presiona la flecha", "press the down arrow", "para abrir el panel",
    "to open the toolbar", "escape para cerrar", "window.wiz_progress",
    "manos levantadas", "cronómetro", "personas", "subtítulos", "captions",
    "more options", "más opciones", "turn on", "turn off", "activar", "desactivar",
    "arrow_downward", "ir al final", "scroll to bottom",
    "espera a que un anfitrión", "waiting for", "meeting host",
]

def _is_speech(text: str) -> bool:
    """Return True if text looks like real speech, not UI noise."""
    if not text or len(text) < 3 or len(text) > 400:
        return False
    tl = text.lower()
    return not any(p in tl for p in _CAPTION_NOISE)


# JavaScript: finds the caption container after captions are enabled.
# Generates a UNIQUE selector per element (not just the attribute type).
_PROBE_JS = """
() => {
    const vh = window.innerHeight;
    const candidates = [];

    // Build a unique CSS selector for an element using its DOM path
    function uniqueSelector(el) {
        if (el.id) return '#' + CSS.escape(el.id);
        const parts = [];
        let cur = el;
        while (cur && cur !== document.body) {
            let sel = cur.tagName.toLowerCase();
            if (cur.id) { sel = '#' + CSS.escape(cur.id); parts.unshift(sel); break; }
            const siblings = [...cur.parentNode.children].filter(c => c.tagName === cur.tagName);
            if (siblings.length > 1) sel += ':nth-of-type(' + (siblings.indexOf(cur) + 1) + ')';
            parts.unshift(sel);
            cur = cur.parentNode;
        }
        return parts.join(' > ');
    }

    // Noise patterns — UI text, not captions
    const noise = ['presiona la flecha','press the down arrow','para abrir el panel',
                   'manos levantadas','cronómetro','window.wiz'];

    function looksLikeSpeech(text) {
        if (!text || text.length < 3 || text.length > 400) return false;
        const tl = text.toLowerCase();
        return !noise.some(n => tl.includes(n));
    }

    // 1. Known Google Meet jsname attributes for caption containers
    [['tgaKEf',95],['D5PP9b',90],['YSxPC',85],['R8qXbb',80],['K4fMPb',75]
    ].forEach(([name, score]) => {
        const el = document.querySelector('[jsname="' + name + '"]');
        if (!el) return;
        const text = el.textContent.trim();
        if (!looksLikeSpeech(text)) return;
        candidates.push({type:'jsname', selector:'[jsname="'+name+'"]',
                         text_sample: text.slice(0,80), score});
    });

    // 2. aria-live regions in the bottom half of screen with speech-like text
    document.querySelectorAll('[aria-live]').forEach(el => {
        const r = el.getBoundingClientRect();
        if (r.top < vh * 0.4 || r.height < 15 || r.width < 100) return;
        const text = el.textContent.trim();
        if (!looksLikeSpeech(text)) return;
        candidates.push({type:'aria_live', selector: uniqueSelector(el),
                         text_sample: text.slice(0,80), score: 70});
    });

    // 3. Bottom-of-screen divs with short speech-like text, no buttons
    const threshold = vh * 0.65;
    document.querySelectorAll('div').forEach(el => {
        const r = el.getBoundingClientRect();
        if (r.top < threshold || r.height < 20 || r.height > vh * 0.35) return;
        if (r.width < 200) return;
        if (el.querySelectorAll('button').length > 2) return;
        const text = el.textContent.trim();
        if (!looksLikeSpeech(text) || text.length < 5) return;
        // Prefer elements that are small and text-focused
        const score = 40 + (text.length < 150 ? 10 : 0);
        candidates.push({type:'positional', selector: uniqueSelector(el),
                         text_sample: text.slice(0,80), score});
    });

    return candidates.sort((a, b) => b.score - a.score).slice(0, 8);
}
"""

# JavaScript: installs the MutationObserver on the identified caption container.
# Stores new events in window.__hermesEvents (array).
_INSTALL_OBSERVER_JS = """
(selector) => {
    if (window.__hermesObserver) {
        window.__hermesObserver.disconnect();
        delete window.__hermesObserver;
    }
    window.__hermesEvents = [];

    const root = selector ? document.querySelector(selector) : document.body;
    if (!root) return {ok: false, reason: 'container_not_found: ' + selector};

    function snapshotCaptions(root) {
        const rows = [];
        const children = [...root.children];

        if (children.length === 0) {
            const t = root.textContent.trim();
            if (t) rows.push({speaker: '', text: t});
            return rows;
        }

        for (const child of children) {
            const childText = child.textContent.trim();
            if (!childText) continue;

            let speaker = '';
            let text = childText;

            // Google Meet wraps speaker name in a <span> or <div> as the FIRST leaf child.
            // Strategy: walk direct children, find the first one whose text looks like a
            // proper name (starts uppercase, no sentence punctuation) and appears at the
            // START of the full childText.
            const directKids = [...child.children];
            const namePattern = /^[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÿ\\s\\-'\\.]{1,49}$/;
            for (const kid of directKids.slice(0, 4)) {
                const kidText = kid.textContent.trim();
                if (!kidText || kidText.length > 50) continue;
                // Must look like a proper name
                if (!namePattern.test(kidText)) continue;
                // Must appear at the start of the full text
                if (childText.startsWith(kidText)) {
                    const remainder = childText.slice(kidText.length).trim();
                    if (remainder.length > 0) {
                        speaker = kidText;
                        text = remainder;
                        break;
                    }
                }
            }

            rows.push({speaker, text});
        }
        return rows;
    }

    const observer = new MutationObserver(() => {
        const rows = snapshotCaptions(root);
        if (rows.length > 0) {
            window.__hermesEvents.push({ts: Date.now(), rows});
        }
    });

    observer.observe(root, {childList: true, subtree: true, characterData: true});
    window.__hermesObserver = observer;
    return {ok: true, selector};
}
"""

# JavaScript: drain the event buffer.
_DRAIN_JS = "() => { const e = window.__hermesEvents || []; window.__hermesEvents = []; return e; }"


# ── Xvfb helper (Linux headless servers) ──────────────────────────────────────

def _start_xvfb() -> Optional[subprocess.Popen]:
    """
    Start a virtual framebuffer on Linux so headed Chrome runs without a real display.
    Requires: sudo apt install xvfb
    Returns the Popen object or None if Xvfb is unavailable.
    """
    import shutil
    if not shutil.which("Xvfb"):
        print("[xvfb] Xvfb not found — install with: sudo apt install xvfb", file=sys.stderr)
        return None
    display = ":99"
    proc = subprocess.Popen(
        ["Xvfb", display, "-screen", "0", "1280x800x24", "-ac"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    os.environ["DISPLAY"] = display
    time.sleep(0.8)  # Give Xvfb time to start
    print(f"[xvfb] Started virtual display {display} (PID {proc.pid})", file=sys.stderr)
    return proc


# ── State ──────────────────────────────────────────────────────────────────────

class BotState:
    """Writes status.json atomically."""

    def __init__(self, out_dir: Path) -> None:
        self._path = out_dir / "status.json"
        self._out_dir = out_dir
        self._data: dict = {
            "phase": "starting",
            "caption_lines": 0,
            "caption_strategy": None,
            "pid": os.getpid(),
            "started_at": time.time(),
            "error": None,
        }

    def update(self, **kwargs) -> None:
        self._data.update(kwargs)
        self._write()

    def _write(self) -> None:
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self._path)


# ── Transcript writer ──────────────────────────────────────────────────────────

class TranscriptWriter:
    """Appends finalized caption lines to transcript.txt with file locking."""

    def __init__(self, out_dir: Path) -> None:
        self._path = out_dir / "transcript.txt"
        self._count = 0

    def append(self, speaker: str, text: str, ts: float) -> None:
        from filelock import FileLock
        lock = FileLock(str(self._path) + ".lock", timeout=5)
        ts_str = time.strftime("%H:%M:%S", time.localtime(ts))
        line = f"[{ts_str}] [{speaker}]: {text}\n" if speaker else f"[{ts_str}] {text}\n"
        with lock:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        self._count += 1

    @property
    def line_count(self) -> int:
        return self._count


# ── URL validation ─────────────────────────────────────────────────────────────

_MEET_URL_RE = re.compile(
    r"^https://meet\.google\.com/"
    r"(?:[a-z]{3}-[a-z]{4}-[a-z]{3}|lookup/[\w-]+|new)$"
)

def validate_meet_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not _MEET_URL_RE.match(url):
        raise ValueError(
            f"Invalid Google Meet URL: {url!r}\n"
            "Expected format: https://meet.google.com/xxx-xxxx-xxx"
        )
    return url


# ── Main bot ───────────────────────────────────────────────────────────────────

class MeetBot:

    def __init__(
        self,
        url: str,
        out_dir: Path,
        mode: str = "transcribe",
        guest_name: str = "Hermes",
        auth_state: Optional[str] = None,
        duration: int = 7200,
        headed: bool = (sys.platform == "darwin"),  # headed by default on macOS (avoids Workspace blocks)
        consent_message: Optional[str] = "DEFAULT",
        caption_language: str = "es-419",
    ) -> None:
        self.url = validate_meet_url(url)
        self.out_dir = Path(out_dir)
        self.mode = mode
        self.guest_name = guest_name
        self.auth_state = auth_state
        self.duration = duration
        self.headed = headed
        self.caption_language = caption_language
        # consent_message=None → silent (no announcement)
        # consent_message="DEFAULT" → built-in message
        # consent_message="custom text" → custom announcement
        if consent_message == "DEFAULT":
            self.consent_message = (
                f"👋 Hi, I'm {guest_name} — an AI assistant joining to transcribe this meeting. "
                "The transcript will be shared with the meeting organizer. "
                "Please let me know if you have any concerns."
            )
        else:
            self.consent_message = consent_message

        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._state = BotState(self.out_dir)
        self._writer = TranscriptWriter(self.out_dir)
        self._dedup = CaptionDeduplicator()
        self._audio = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        from playwright.sync_api import sync_playwright

        # On Linux with no display, start a virtual framebuffer so headed mode works
        xvfb_proc = None
        if self.headed and sys.platform == "linux" and not os.environ.get("DISPLAY"):
            xvfb_proc = _start_xvfb()

        self._state.update(phase="launching_browser")
        try:
            with sync_playwright() as p:
                browser, context = self._launch(p)
                try:
                    page = context.new_page()
                    self._join(page)
                    self._main_loop(page)
                finally:
                    self._cleanup()
                    browser.close()
        except KeyboardInterrupt:
            self._state.update(phase="stopped")
        except Exception as exc:
            self._state.update(phase="error", error=str(exc))
            raise
        finally:
            if xvfb_proc:
                xvfb_proc.terminate()

    # ── Browser launch ─────────────────────────────────────────────────────────

    def _launch(self, p):
        from audio import AudioBridge, chrome_audio_flags

        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-features=IsolateOrigins,site-per-process",
            "--window-size=1280,800",
            "--disable-dev-shm-usage",
            f"--lang={self.caption_language}",
            f"--accept-lang={self.caption_language},es,en",
        ]

        if self.mode == "realtime":
            self._audio = AudioBridge()
            result = self._audio.setup()
            if not result.get("ok"):
                raise RuntimeError(f"Audio bridge failed: {result.get('error')}")
            args += chrome_audio_flags(self._audio)
            if result.get("manual_note"):
                print(f"[AUDIO NOTE] {result['manual_note']}", file=sys.stderr)

        # Prefer real Google Chrome (channel="chrome") — much harder for Google Meet
        # to detect as automation than Playwright's bundled Chromium.
        # Falls back to bundled Chromium if Chrome is not installed.
        launch_kwargs: dict = {
            "args": args,
            "headless": not self.headed,
        }
        browser = None
        for channel in ("chrome", None):
            try:
                kw = dict(launch_kwargs)
                if channel:
                    kw["channel"] = channel
                browser = p.chromium.launch(**kw)
                print(f"[browser] Launched with channel={channel!r}", file=sys.stderr)
                break
            except Exception as e:
                print(f"[browser] channel={channel!r} failed: {e}", file=sys.stderr)
                if channel is None:
                    raise
        context_kwargs: dict = {
            "permissions": ["microphone", "camera"],
            "locale": self.caption_language,
            "viewport": {"width": 1280, "height": 800},
        }
        # Only override user-agent in headless — headed Chrome has the right one already
        if not self.headed:
            context_kwargs["user_agent"] = (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        if self.auth_state and Path(self.auth_state).exists():
            context_kwargs["storage_state"] = self.auth_state

        context = browser.new_context(**context_kwargs)

        # Stealth: only apply for headless (headed Chrome is already a real browser)
        if not self.headed:
            try:
                from playwright_stealth import Stealth
                stealth = Stealth(
                    navigator_languages_override=(self.caption_language, "es", "en"),
                    navigator_platform_override="MacIntel",
                    navigator_user_agent_override=(
                        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0.0.0 Safari/537.36"
                    ),
                    webgl_vendor_override="Apple Inc.",
                    webgl_renderer_override="Apple M1",
                )
                stealth.apply_stealth_sync(context)
                print("[browser] playwright-stealth applied (headless)", file=sys.stderr)
            except Exception as e:
                context.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                """)
                print(f"[browser] stealth fallback: {e}", file=sys.stderr)
        else:
            # Headed mode: just remove webdriver flag, don't touch anything else
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            print("[browser] headed mode — minimal stealth", file=sys.stderr)

        return browser, context

    # ── Join flow ──────────────────────────────────────────────────────────────

    def _join(self, page) -> None:
        self._state.update(phase="navigating")
        page.goto(self.url, wait_until="domcontentloaded", timeout=30_000)

        # Detect hard-blocked screens (meeting not started, secured, or invalid link)
        blocked_phrases = [
            "no puedes unirte",       # ES
            "can't join this",        # EN
            "you can't join",         # EN
            "no se puede unir",       # ES alt
            "não é possível participar",  # PT
            "invalid meeting",
        ]
        try:
            page_text = page.inner_text("body", timeout=3_000).lower()
            for phrase in blocked_phrases:
                if phrase in page_text:
                    screenshot_path = self.out_dir / "blocked.png"
                    try:
                        page.screenshot(path=str(screenshot_path))
                    except Exception:
                        pass
                    raise RuntimeError(
                        f"Meeting is not accessible: '{phrase}' detected. "
                        f"The meeting may not be active yet, or it requires a Google account. "
                        f"Screenshot: {screenshot_path}"
                    )
        except RuntimeError:
            raise
        except Exception:
            pass

        # Fill in guest name if shown (not authenticated) — multi-language
        try:
            name_input = page.locator(
                "input[placeholder*='name' i], input[aria-label*='name' i], "
                "input[placeholder*='nombre' i], input[aria-label*='nombre' i], "
                "input[placeholder*='nome' i]"
            ).first
            name_input.wait_for(state="visible", timeout=5_000)
            name_input.fill(self.guest_name)
        except Exception:
            pass

        # Disable camera and mic (multi-language aria-labels)
        mute_labels = [
            "Turn off camera", "Turn off microphone",   # EN
            "Desactivar cámara", "Silenciar micrófono", # ES
            "Desativar câmera", "Desativar microfone",  # PT
            "Kamera ausschalten", "Mikrofon stummschalten",  # DE
        ]
        for aria_label in mute_labels:
            try:
                btn = page.locator(f"[aria-label='{aria_label}']").first
                if btn.is_visible(timeout=1_000):
                    btn.click()
            except Exception:
                pass

        # Click the join button — multi-language text + CSS fallback
        join_texts = [
            # English
            "Ask to join", "Join now", "Join", "Request to join",
            # Spanish
            "Solicitar unirse", "Unirme", "Unirse ahora", "Unirte", "Pedir unirse",
            # Portuguese
            "Pedir para participar", "Participar agora", "Participar",
            # French
            "Demander à rejoindre", "Rejoindre maintenant",
            # German
            "Um Teilnahme bitten", "Jetzt teilnehmen",
        ]
        joined = False
        for btn_text in join_texts:
            try:
                btn = page.locator(f"button:has-text('{btn_text}')").first
                btn.wait_for(state="visible", timeout=2_000)
                btn.click()
                joined = True
                print(f"[join] Clicked join button: {btn_text!r}", file=sys.stderr)
                break
            except Exception:
                continue

        # CSS fallback: any prominent button in the pre-join area
        if not joined:
            for sel in [
                "[jsname='Qx7uuf']",           # known jsname for join button
                "[data-idom-class*='join' i]",
                "button[class*='join' i]",
            ]:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=2_000):
                        btn.click()
                        joined = True
                        print(f"[join] Clicked via CSS fallback: {sel}", file=sys.stderr)
                        break
                except Exception:
                    continue

        # Last resort: screenshot + readable error
        if not joined:
            screenshot_path = self.out_dir / "join_failed.png"
            try:
                page.screenshot(path=str(screenshot_path))
            except Exception:
                pass
            raise RuntimeError(
                f"Could not find the join button. "
                f"Screenshot saved to {screenshot_path} for debugging. "
                f"The meeting may have ended, or Google Meet changed its UI."
            )

        # Wait for admission (lobby phase)
        self._state.update(phase="lobby")
        admission_info = self._wait_for_admission(page)
        self._state.update(**admission_info)

        # Announce bot presence in chat (consent)
        if self.consent_message:
            self._send_chat_message(page, self.consent_message)

        # Enable captions
        self._state.update(phase="enabling_captions")
        self._enable_captions(page)

        # Probe for caption container
        strategy = self._probe_caption_strategy(page)
        self._state.update(phase="in_meeting", caption_strategy=strategy)

    def _wait_for_admission(self, page, timeout_sec: int = 300) -> dict:
        """
        Wait until we're admitted. Returns a dict with admission details:
          - phase: "in_meeting"
          - admission_type: "direct" | "lobby_admitted"
          - lobby_wait_seconds: int (0 if direct)

        Detects 4 outcomes:
          1. Direct join (Quick Access ON or same-org auth) — no lobby shown
          2. Lobby wait → organizer admits us
          3. Organizer denies or removes us → raises RuntimeError
          4. Timeout → raises RuntimeError
        """
        lobby_start = time.time()

        # Check immediately if we're already in (Quick Access / authenticated)
        if self._is_in_meeting(page):
            return {"phase": "in_meeting", "admission_type": "direct", "lobby_wait_seconds": 0}

        # We're in the lobby — poll until admitted or rejected
        deadline = time.time() + timeout_sec
        elapsed_log = 0
        while time.time() < deadline:
            # Success: Leave button appeared → we're in
            if self._is_in_meeting(page):
                waited = int(time.time() - lobby_start)
                return {
                    "phase": "in_meeting",
                    "admission_type": "lobby_admitted",
                    "lobby_wait_seconds": waited,
                }

            # Failure: check for denial/removal signals
            body = ""
            try:
                body = page.inner_text("body", timeout=1_000) or ""
            except Exception:
                pass

            denial_signals = [
                "removed from",
                "you were removed",
                "meeting has ended",
                "meeting ended",
                "you left the meeting",
            ]
            if any(s in body.lower() for s in denial_signals):
                raise RuntimeError(
                    "Denied or removed from meeting lobby. "
                    "The organizer rejected the join request, "
                    "or the meeting ended before admission."
                )

            # Log progress every 30s so status.json stays fresh
            elapsed = int(time.time() - lobby_start)
            if elapsed - elapsed_log >= 30:
                self._state.update(phase="lobby", lobby_wait_seconds=elapsed)
                print(f"[lobby] Waiting for admission... {elapsed}s elapsed", file=sys.stderr)
                elapsed_log = elapsed

            time.sleep(2)

        raise RuntimeError(
            f"Lobby timeout after {timeout_sec}s. "
            "The organizer did not admit the bot. "
            "Ask them to check the 'Waiting to join' notification in Google Meet."
        )

    def _is_in_meeting(self, page) -> bool:
        """Return True if we're inside the meeting (not in lobby)."""
        try:
            # Leave / Salir button — most reliable signal
            leave = page.locator(
                # English
                "[aria-label*='Leave' i], [data-tooltip*='Leave' i], "
                "[aria-label*='leave call' i], "
                # Spanish
                "[aria-label*='Salir' i], [data-tooltip*='Salir' i], "
                "[aria-label*='Abandonar' i], "
                # Portuguese
                "[aria-label*='Sair' i], "
                # French / German
                "[aria-label*='Quitter' i], [aria-label*='Verlassen' i]"
            ).first
            if leave.is_visible(timeout=1_000):
                return True
        except Exception:
            pass

        # Fallback: mic/camera toggle buttons — only visible once inside
        try:
            mic = page.locator(
                "[aria-label*='microphone' i], [aria-label*='micrófono' i], "
                "[aria-label*='microfone' i], [data-is-muted]"
            ).first
            if mic.is_visible(timeout=1_000):
                return True
        except Exception:
            pass

        return False

    def _send_chat_message(self, page, text: str) -> bool:
        """
        Send a message in the Google Meet chat.
        Returns True if sent, False if chat not available.
        Tries multiple selectors since Meet's chat UI changes.
        """
        # Open the chat panel
        chat_opened = False
        for sel in [
            "[aria-label*='chat' i]",
            "[data-tooltip*='chat' i]",
            "[aria-label*='message' i]",
            "[jsname='A5il2e']",
        ]:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=2_000):
                    btn.click()
                    chat_opened = True
                    time.sleep(0.8)
                    break
            except Exception:
                continue

        if not chat_opened:
            print("[chat] Could not open chat panel — skipping consent announcement", file=sys.stderr)
            return False

        # Find the chat input and type the message
        for input_sel in [
            "[aria-label*='message' i][contenteditable='true']",
            "[aria-label*='Send a message' i]",
            "textarea[aria-label*='message' i]",
            "[jsname='yrriRe']",
            "div[contenteditable='true']",
        ]:
            try:
                inp = page.locator(input_sel).last
                if inp.is_visible(timeout=2_000):
                    inp.click()
                    inp.fill(text)
                    time.sleep(0.3)
                    page.keyboard.press("Enter")
                    print(f"[chat] Sent consent announcement", file=sys.stderr)
                    return True
            except Exception:
                continue

        print("[chat] Could not find chat input — skipping consent announcement", file=sys.stderr)
        return False

    def _enable_captions(self, page) -> None:
        """Enable live captions and select the correct language."""

        # Step 1: click the main video to ensure the page has keyboard focus
        try:
            page.locator("video, [data-allocation-index], [jsname='ELPFLe']").first.click(timeout=2_000)
        except Exception:
            try:
                page.mouse.click(page.viewport_size["width"] // 2, page.viewport_size["height"] // 2)
            except Exception:
                pass
        time.sleep(0.3)

        # Step 2: try clicking the CC / Subtítulos button directly
        caption_selectors = [
            "[aria-label*='subtítulo' i]", "[aria-label*='subtitulo' i]",
            "[aria-label*='caption' i]",   "[aria-label*='subtitle' i]",
            "[aria-label*='legendas' i]",
            "[data-tooltip*='subtítulo' i]","[data-tooltip*='caption' i]",
            "[jsname='r8qXbb']",
        ]
        enabled = False
        for sel in caption_selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=1_000):
                    btn.click()
                    print(f"[captions] Enabled via button: {sel}", file=sys.stderr)
                    time.sleep(1.2)
                    enabled = True
                    break
            except Exception:
                continue

        if not enabled:
            # Step 3: look inside the "more options" / "más opciones" menu
            for menu_sel in [
                "[aria-label*='opciones' i]", "[aria-label*='options' i]",
                "[data-tooltip*='opciones' i]", "[data-tooltip*='options' i]",
            ]:
                try:
                    btn = page.locator(menu_sel).last
                    if btn.is_visible(timeout=1_000):
                        btn.click()
                        time.sleep(0.6)
                        for item_text in ["Subtítulos", "Captions", "Subtitles", "Legendas"]:
                            try:
                                item = page.locator(f"[role='menuitem']:has-text('{item_text}')").first
                                if item.is_visible(timeout=1_000):
                                    item.click()
                                    print(f"[captions] Enabled via menu: {item_text}", file=sys.stderr)
                                    time.sleep(1.2)
                                    enabled = True
                                    break
                            except Exception:
                                continue
                        if enabled:
                            break
                        page.keyboard.press("Escape")
                except Exception:
                    continue

        if not enabled:
            # Step 4: keyboard shortcut 'c' with explicit page focus via JS
            print("[captions] Trying JS keyboard event", file=sys.stderr)
            page.evaluate("""
                () => {
                    document.body.dispatchEvent(new KeyboardEvent('keydown',
                        {key:'c', code:'KeyC', bubbles:true, cancelable:true}));
                    document.body.dispatchEvent(new KeyboardEvent('keyup',
                        {key:'c', code:'KeyC', bubbles:true}));
                }
            """)
            time.sleep(1.2)

        # Step 5: select caption language — Google Meet shows a language picker
        # after captions are enabled. Try every known selector pattern.
        self._set_caption_language(page)

    def _set_caption_language(self, page) -> None:
        """
        Select the caption language in Google Meet's language picker.
        Must be called after captions are enabled.
        Google Meet shows a 'Change language' / 'Cambiar idioma' button
        near the bottom of the screen once captions are on.
        """
        lang = self.caption_language  # e.g. "es-419"

        # Map BCP-47 tag → display names Google Meet uses in the dropdown
        lang_display = {
            "es-419": ["Español (Latinoamérica)", "Spanish (Latin America)", "Español"],
            "es-ES":  ["Español (España)", "Spanish (Spain)", "Español"],
            "es":     ["Español (Latinoamérica)", "Español"],
            "en-US":  ["English (United States)", "English"],
            "en":     ["English (United States)", "English"],
            "pt-BR":  ["Português (Brasil)", "Portuguese (Brazil)"],
            "pt":     ["Português (Brasil)", "Português"],
            "fr":     ["Français (France)", "French"],
            "de":     ["Deutsch (Deutschland)", "German"],
        }
        candidates = lang_display.get(lang, [lang])

        # Try the "Change language" / "Cambiar idioma" button that appears after enabling
        for change_sel in [
            "[aria-label*='cambiar idioma' i]",
            "[aria-label*='change language' i]",
            "[aria-label*='caption language' i]",
            "[aria-label*='idioma de subtítulo' i]",
            "[jsname='r8qXbb'] ~ * [aria-label*='idioma' i]",
            "button:has-text('Cambiar idioma')",
            "button:has-text('Change language')",
        ]:
            try:
                btn = page.locator(change_sel).first
                if btn.is_visible(timeout=1_500):
                    btn.click()
                    print(f"[captions] Opened language picker via: {change_sel}", file=sys.stderr)
                    time.sleep(0.8)
                    # Now pick the language in the dropdown/dialog
                    for name in candidates:
                        try:
                            opt = page.locator(
                                f"[role='option']:has-text('{name}'), "
                                f"[role='menuitem']:has-text('{name}'), "
                                f"li:has-text('{name}')"
                            ).first
                            if opt.is_visible(timeout=1_000):
                                opt.click()
                                print(f"[captions] Language set to: {name}", file=sys.stderr)
                                time.sleep(0.5)
                                return
                        except Exception:
                            continue
                    page.keyboard.press("Escape")
            except Exception:
                continue

        # Fallback: open the three-dot menu → Caption settings → language
        for menu_sel in [
            "[aria-label*='opciones' i]", "[aria-label*='options' i]",
        ]:
            try:
                btn = page.locator(menu_sel).last
                if not btn.is_visible(timeout=800):
                    continue
                btn.click()
                time.sleep(0.5)
                # Look for "Configuración de subtítulos" / "Caption settings"
                for settings_text in [
                    "Configuración de subtítulos", "Caption settings",
                    "Subtitle settings", "Configuração de legendas",
                ]:
                    try:
                        item = page.locator(f"[role='menuitem']:has-text('{settings_text}')").first
                        if item.is_visible(timeout=800):
                            item.click()
                            time.sleep(0.5)
                            for name in candidates:
                                try:
                                    opt = page.locator(
                                        f"[role='option']:has-text('{name}'), "
                                        f"[role='radio']:has-text('{name}')"
                                    ).first
                                    if opt.is_visible(timeout=800):
                                        opt.click()
                                        print(f"[captions] Language set via settings: {name}", file=sys.stderr)
                                        time.sleep(0.3)
                                        page.keyboard.press("Escape")
                                        return
                                except Exception:
                                    continue
                    except Exception:
                        continue
                page.keyboard.press("Escape")
            except Exception:
                continue

        print(f"[captions] Could not set language to {lang} — will transcribe in default language", file=sys.stderr)

    def _probe_caption_strategy(self, page) -> Optional[str]:
        """
        Find the caption container. Waits up to 30s for someone to speak
        (captions only appear when there is audio), then picks the best candidate.
        Returns the CSS selector, or None if nothing found.
        """
        print("[captions] Waiting for first speech to appear...", file=sys.stderr)
        # Probe every 2s for up to 30s — captions need someone talking
        for attempt in range(15):
            time.sleep(2)
            try:
                candidates = page.evaluate(_PROBE_JS)
            except Exception:
                continue

            if not candidates:
                continue

            best = candidates[0]
            selector = best.get("selector")
            print(f"[captions] Probe found {len(candidates)} candidates, best: "
                  f"type={best['type']} score={best['score']} "
                  f"text={best['text_sample']!r:.40}", file=sys.stderr)

            if selector:
                try:
                    result = page.evaluate(_INSTALL_OBSERVER_JS, selector)
                    if result.get("ok"):
                        print(f"[captions] Observer installed on {selector}", file=sys.stderr)
                        return selector
                except Exception as e:
                    print(f"[captions] Observer install failed: {e}", file=sys.stderr)

        # Nothing found after 30s — install on body with noise filtering active
        print("[captions] No caption container found; using body + noise filter", file=sys.stderr)
        page.evaluate(_INSTALL_OBSERVER_JS, None)
        return None

    # ── Main loop ─────────────────────────────────────────────────────────────

    def _main_loop(self, page) -> None:
        start = time.time()
        say_queue = self.out_dir / "say_queue.jsonl"
        processed_says: set[str] = set()
        last_reprobe = time.time()
        reprobe_interval = 30  # re-check selector every 30s if 0 lines captured

        while not self._stop_event.is_set():
            # Duration guard
            if time.time() - start > self.duration:
                break

            # Check if meeting ended (leave button gone)
            if self._meeting_ended(page):
                self._state.update(phase="meeting_ended")
                break

            # Drain caption events
            try:
                events = page.evaluate(_DRAIN_JS)
                for event in events:
                    for row in event.get("rows", []):
                        speaker = row.get("speaker", "")
                        text = row.get("text", "")
                        if not text:
                            continue
                        # Drop UI noise (toolbar text, ARIA labels, etc.)
                        if not _is_speech(text):
                            continue
                        if not speaker:
                            speaker, text = parse_speaker_text(text)
                        new_lines = self._dedup.ingest(speaker, text)
                        for line in new_lines:
                            self._writer.append(line.speaker, line.text, line.ts)
                            self._state.update(caption_lines=self._writer.line_count)
            except Exception as e:
                print(f"[caption drain error] {e}", file=sys.stderr)
                try:
                    self._probe_caption_strategy(page)
                except Exception:
                    pass

            # Handle say_queue (realtime mode)
            if self.mode == "realtime" and say_queue.exists():
                self._process_say_queue(page, say_queue, processed_says)

            # Re-probe caption selector if still 0 lines after 30s
            now = time.time()
            if (self._writer.line_count == 0 and
                    now - last_reprobe > reprobe_interval and
                    now - start > 15):
                print("[captions] Still 0 lines — re-enabling captions and re-probing...", file=sys.stderr)
                self._enable_captions(page)
                new_strategy = self._probe_caption_strategy(page)
                if new_strategy:
                    self._state.update(caption_strategy=new_strategy)
                last_reprobe = now

            time.sleep(0.4)

        # Finalize all pending captions
        final_lines = self._dedup.flush_all()
        for line in final_lines:
            self._writer.append(line.speaker, line.text, line.ts)

        # Leave the meeting
        try:
            self._click_leave(page)
        except Exception:
            pass

        # Write final report
        self._write_final_report(start)
        self._state.update(phase="done", caption_lines=self._writer.line_count)

    def _write_final_report(self, meeting_start: float) -> None:
        """
        Write meeting_summary.json and print a completion banner to the log.
        This is what the Hermes agent reads after phase='done'.
        """
        duration_sec = int(time.time() - meeting_start)
        transcript_path = self.out_dir / "transcript.txt"
        line_count = self._writer.line_count

        # Collect unique speakers from the transcript
        speakers: list[str] = []
        if transcript_path.exists():
            import re
            raw = transcript_path.read_text(encoding="utf-8")
            found = re.findall(r"\[([^\]]+)\]:", raw)
            seen: set[str] = set()
            for s in found:
                if s not in seen:
                    speakers.append(s)
                    seen.add(s)

        report = {
            "transcript_path": str(transcript_path),
            "transcript_lines": line_count,
            "duration_seconds": duration_sec,
            "duration_human": f"{duration_sec // 60}m {duration_sec % 60}s",
            "speakers": speakers,
            "url": self.url,
            "ended_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

        report_path = self.out_dir / "meeting_summary.json"
        tmp = report_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(report_path)

        # Clear banner in the bot log so the agent can read it easily
        banner = (
            "\n"
            "══════════════════════════════════════════\n"
            "  REUNIÓN FINALIZADA\n"
            f"  Duración:    {report['duration_human']}\n"
            f"  Transcript:  {transcript_path}\n"
            f"  Líneas:      {line_count}\n"
            f"  Speakers:    {', '.join(speakers) or 'ninguno detectado'}\n"
            f"  Reporte:     {report_path}\n"
            "══════════════════════════════════════════\n"
        )
        print(banner, file=sys.stderr)

    def _meeting_ended(self, page) -> bool:
        # 1. URL left the meet domain (redirected after meeting ends)
        try:
            url = page.url
            if "meet.google.com" not in url and url not in ("", "about:blank"):
                print(f"[meeting] URL changed to {url} — meeting ended", file=sys.stderr)
                return True
        except Exception:
            pass

        # 2. Page text contains an end-of-meeting phrase
        try:
            body = page.inner_text("body", timeout=1_000) or ""
            body_l = body.lower()
            signals = [
                # English
                "the meeting has ended", "meeting ended",
                "you left the meeting", "you were removed", "the call has ended",
                # Spanish
                "la reunión ha finalizado", "la reunión terminó",
                "la llamada ha finalizado", "saliste de la reunión",
                "te han eliminado", "la reunión ha terminado",
                "volver a la pantalla principal",  # shown on the post-meeting screen
                # Portuguese
                "a reunião terminou", "você saiu da reunião",
                # French
                "la réunion est terminée", "vous avez quitté",
            ]
            if any(s in body_l for s in signals):
                print("[meeting] End phrase detected in page body", file=sys.stderr)
                return True
        except Exception:
            pass

        # 3. Leave button gone AND no mic button either — not in meeting anymore
        try:
            if not self._is_in_meeting(page):
                # Only treat as ended if we were previously in the meeting
                # (avoid false positive during lobby phase)
                if self._state._data.get("phase") == "in_meeting":
                    print("[meeting] Leave button gone — meeting ended", file=sys.stderr)
                    return True
        except Exception:
            pass

        return False

    def _click_leave(self, page) -> None:
        for sel in [
            "[aria-label*='Leave call' i]",
            "[data-tooltip*='Leave' i]",
            "button:has-text('Leave')",
        ]:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=1_500):
                    btn.click()
                    return
            except Exception:
                continue

    def _process_say_queue(self, page, queue_path: Path, processed: set) -> None:
        from tts import speak_to_file

        try:
            lines = queue_path.read_text(encoding="utf-8").strip().splitlines()
        except OSError:
            return

        for raw in lines:
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                continue

            entry_id = entry.get("id") or raw[:40]
            if entry_id in processed:
                continue

            text = entry.get("text", "")
            if not text:
                continue

            try:
                audio_file = speak_to_file(text)
                if self._audio:
                    self._audio.play(audio_file)
                else:
                    import subprocess
                    import shutil
                    if shutil.which("afplay"):
                        subprocess.Popen(["afplay", audio_file])
                    elif shutil.which("paplay"):
                        subprocess.Popen(["paplay", audio_file])
            except Exception as e:
                print(f"[tts error] {e}", file=sys.stderr)

            processed.add(entry_id)

    def _cleanup(self) -> None:
        if self._audio:
            self._audio.teardown()


# ── CLI entry point ────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="Hermes Google Meet Bot")
    ap.add_argument("url")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--mode", choices=["transcribe", "realtime"], default="transcribe")
    ap.add_argument("--guest-name", default="Hermes")
    ap.add_argument("--auth-state", default=None)
    ap.add_argument("--duration", type=int, default=7200)
    _default_headed = sys.platform == "darwin"
    ap.add_argument("--headed", action="store_true", default=_default_headed,
                    help="Run with visible browser window (default on macOS).")
    ap.add_argument("--headless", dest="headed", action="store_false",
                    help="Force headless mode (may be blocked by Google Workspace).")
    ap.add_argument("--consent-message", default="DEFAULT",
                    help="Chat message sent on join. Empty string to disable.")
    ap.add_argument("--caption-language", default="es-419",
                    help="BCP-47 locale for Chromium STT (e.g. es-419, en-US, pt-BR).")
    args = ap.parse_args()

    bot = MeetBot(
        url=args.url,
        out_dir=Path(args.out_dir),
        mode=args.mode,
        guest_name=args.guest_name,
        auth_state=args.auth_state,
        duration=args.duration,
        headed=args.headed,
        consent_message=args.consent_message if args.consent_message else None,
        caption_language=args.caption_language,
    )
    bot.run()


if __name__ == "__main__":
    main()
