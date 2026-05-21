# MEETHERMES — Development Guide

> Estado: en desarrollo activo. Bot funcional en macOS. Linux requiere Xvfb.

---

## Arquitectura general

```
cli.py / tools.py / __init__.py
        ↓  llama a
process_manager.py          ← gestiona el subprocess, escribe .active.json
        ↓  lanza como subprocess
meet_bot.py                 ← Playwright + lógica de la meet
    ├── transcriber.py      ← deduplicación de captions rolling
    ├── audio.py            ← bridge de audio virtual (realtime mode)
    ├── tts.py              ← text-to-speech (edge-tts / say / espeak)
    └── summarizer.py       ← resumen post-reunión vía Claude API
config.py                   ← carga config.toml + env vars
```

### Flujo de vida de una sesión

```
cli.py join URL
  → process_manager.start()
      → valida URL
      → mata bot anterior si hay uno
      → lanza meet_bot.py como subprocess (start_new_session=True)
      → escribe ~/.hermes/workspace/meetings/.active.json
      → retorna {ok, session_id, pid, out_dir}

meet_bot.py (subprocess)
  → _launch()       lanza Chrome (channel=chrome con fallback a Chromium)
  → _join()         navega, rellena nombre, mutes cam/mic, clic "Solicitar unirse"
  → _wait_for_admission()   espera hasta 5 min en el lobby
  → _enable_captions()      activa CC + intenta seleccionar idioma
  → _probe_caption_strategy()  encuentra el contenedor DOM correcto
  → _main_loop()    drena eventos del MutationObserver, deduplica, escribe transcript
  → _write_final_report()   genera meeting_summary.json al terminar
```

### Archivos de salida por sesión

```
~/.hermes/workspace/meetings/
├── .active.json          ← sesión activa (pid, url, out_dir, session_id)
├── .active.json.lock     ← filelock para evitar race conditions
└── meet_TIMESTAMP/
    ├── transcript.txt    ← transcripción línea a línea con timestamps
    ├── status.json       ← estado en tiempo real (phase, caption_lines, etc.)
    ├── meeting_summary.json  ← reporte final (speakers, duración, path)
    ├── bot.log           ← stdout/stderr del subprocess
    ├── join_failed.png   ← screenshot si falla el join (debug)
    └── say_queue.jsonl   ← cola de mensajes a decir (modo realtime)
```

---

## Archivos clave

### `meet_bot.py`
El corazón del proyecto. Clases y funciones principales:

| Símbolo | Descripción |
|---------|-------------|
| `MeetBot` | Clase principal. Parámetros: `url, out_dir, mode, guest_name, auth_state, duration, headed, consent_message, caption_language` |
| `_launch()` | Lanza Chrome. Prefiere `channel="chrome"` (Chrome real), fallback a Chromium bundled. Aplica stealth solo en headless. |
| `_join()` | Navega a la URL, detecta pantalla de bloqueo, rellena nombre, silencia cam/mic, hace clic en botón join (multi-idioma). |
| `_wait_for_admission()` | Espera hasta 5 min en lobby. Detecta admisión directa vs. requiere solicitud. |
| `_enable_captions()` | Activa CC. Luego llama `_set_caption_language()`. |
| `_set_caption_language()` | Busca el selector de idioma de captions en Meet y selecciona el idioma configurado. |
| `_probe_caption_strategy()` | Inyecta `_PROBE_JS`, espera 30s a que alguien hable, elige el mejor contenedor DOM. |
| `_main_loop()` | Loop principal: drena eventos JS (`_DRAIN_JS`), filtra ruido, deduplica, escribe transcript. |
| `_meeting_ended()` | Detecta fin: URL cambió + frases en DOM + botón Salir desaparecido. |
| `_write_final_report()` | Escribe `meeting_summary.json` con resumen de la sesión. |
| `_INSTALL_OBSERVER_JS` | JavaScript que instala un MutationObserver en el contenedor de captions. Extrae speaker + texto separados. |
| `_start_xvfb()` | Función módulo-nivel. En Linux sin DISPLAY, lanza Xvfb en `:99`. |
| `validate_meet_url()` | Normaliza y valida URLs de Google Meet. |

**Modo headless vs. headed:**
- `headed=True` por defecto en macOS (`sys.platform == "darwin"`)
- `headed=True` en Linux activa Xvfb automáticamente si no hay DISPLAY
- Headless es bloqueado por Google Workspace (política de organización). Stealth aplicado solo en headless.

### `transcriber.py`
Deduplicación de captions rolling de Google Meet.

**Problema:** Meet envía la misma frase 15-20 veces mientras el STT la construye:
`"Hola"` → `"Hola cómo"` → `"Hola cómo estás"` → `"Hola, ¿cómo estás?"`

**Solución:** `CaptionDeduplicator` mantiene un buffer por speaker. Solo emite cuando:
1. El speaker nuevo no es continuación del anterior (`_is_continuation()`)
2. O han pasado `FINALIZE_GAP_SECONDS = 2.5s` sin actualización

**Anti-duplicado:** Cache de 8s por speaker (`DEDUP_WINDOW_SECONDS`). Previene que el DOM observer re-emita texto ya finalizado que sigue visible en pantalla.

**`_is_continuation(old, new)`** — case-insensitive, strips trailing punctuation, detecta prefijos y variaciones de hasta 3 caracteres finales.

### `process_manager.py`
API de gestión del subprocess. Funciones públicas:

| Función | Descripción |
|---------|-------------|
| `start(url, ...)` | Lanza bot. Aplica defaults de config. Valida URL. Retorna `{ok, session_id, pid, out_dir}`. |
| `status()` | Lee `.active.json` + `status.json`. Adjunta `meeting_summary` si phase=done. |
| `transcript(last=N)` | Lee `transcript.txt` con filelock. |
| `enqueue_say(text)` | Escribe en `say_queue.jsonl` (modo realtime). |
| `stop(reason)` | SIGTERM → espera 10s → SIGKILL. Borra `.active.json`. |

### `config.py`
Prioridad de configuración (mayor a menor):
1. Variables de entorno (`MEET_GUEST_NAME`, `MEET_CONSENT_MESSAGE`, `MEET_MODE`, `MEET_DURATION`, `MEET_LANG`)
2. `~/.hermes/workspace/meetings/config.toml` (usuario)
3. `./config.toml` (plugin, en este repo)
4. Hardcoded defaults

### `config.toml`
```toml
[meet]
guest_name = "Verlina"
caption_language = "es-419"   # BCP-47: es-419, es-ES, en-US, pt-BR, fr-FR
consent_message = "Hola, soy la Asistente AI..."
default_mode = "transcribe"
default_duration = 7200
```

---

## Bugs conocidos y estado

### ✅ Resueltos
| Bug | Fix |
|-----|-----|
| Bot no detecta UI en español ("Solicitar unirse") | Join texts multi-idioma + CSS fallback `[jsname='Qx7uuf']` |
| No detectaba admisión en lobby (buscaba "Leave" en inglés) | Agrega `[aria-label*='Salir' i]`, `[aria-label*='Abandonar' i]`, fallback micrófono |
| Caption probe capturaba todo el DOM (59KB de UI) | `_PROBE_JS` genera selectores únicos por path DOM + `_is_speech()` filtra ruido |
| Rolling updates duplicados (misma frase 15 veces) | `_is_continuation()` strips punctuation + case-insensitive |
| Speaker pegado al texto (`"AstridNo, no."`) | JS verifica que `childText.startsWith(kidText)` y patrón de nombre propio |
| Captions en inglés para conversación en español | Flags `--lang=es-419 --accept-lang=es-419,es,en` + `locale` en Playwright context |
| Headless bloqueado por Google Workspace | `headed=True` por defecto en macOS + Xvfb automático en Linux |
| `playwright-stealth` rompía headed mode | Stealth aplicado solo en headless; headed usa Chrome real sin tocar |
| `ctx_kwargs` not defined después de refactor | Renombrado a `launch_kwargs`, `context_kwargs` separado |
| `\s` en JS regex causaba SyntaxWarning en Python | Escapado como `\\s` en string Python |
| Fin de reunión no detectado | Verifica URL + frases DOM + botón Salir desaparecido |
| `_is_continuation` case-sensitive (`"ok"` ≠ `"Ok"`) | Comparación en lowercase |

### 🔧 Pendientes
| Bug | Descripción | Dónde arreglar |
|-----|-------------|----------------|
| Selector de idioma de captions no funciona | `_set_caption_language()` implementado pero sin confirmar selectores actuales de Meet | `meet_bot.py:_set_caption_language()` — inspeccionar DOM en vivo con `--headed` |
| Captions duplicados en rolling updates | Aún se escriben versiones parciales de la misma frase | `transcriber.py:_SpeakerBuffer.update()` — aumentar `FINALIZE_GAP_SECONDS` o mejorar lógica |
| `"Tú"` como speaker del bot | Meet etiqueta la voz local como "Tú" — el bot no tiene mic pero aparece | Filtrar speaker `"Tú"` / `"You"` en `_main_loop` |
| Mensaje de chat falla | `Could not open chat panel — skipping consent` | `meet_bot.py:_send_chat_consent()` — actualizar selector del botón de chat |
| Resumen automático post-reunión | `meeting_summary.json` se genera pero Hermes no llama `meet_summarize()` automáticamente | `__init__.py` — agregar hook `on_tool_done` o similar |

---

## Cómo testear

### Prueba de deduplicación (sin Meet)
```python
from transcriber import CaptionDeduplicator

d = CaptionDeduplicator()
for text in ["hola", "hola cómo", "Hola, ¿cómo estás?", "Hola, ¿cómo estás? Bien"]:
    lines = d.ingest("Speaker", text)
    if lines:
        print("EMIT:", lines[0].formatted())
lines = d.flush_all()
for l in lines:
    print("FINAL:", l.formatted())
```

### Prueba end-to-end
```bash
source .venv/bin/activate

# 1. Entrar tú primero a la meet
# 2. Lanzar bot
python cli.py join https://meet.google.com/XXX-XXXX-XXX

# 3. Monitorear
python cli.py status

# 4. Ver transcript en tiempo real
python cli.py transcript --last 20

# 5. Al terminar
python cli.py leave          # si no se auto-detectó
python cli.py transcript     # transcript completo
```

### Inspeccionar DOM de captions (debug)
```bash
# Lanzar con headed + pausa para inspeccionar
python meet_bot.py https://meet.google.com/XXX \
  --out-dir /tmp/test --headed --duration 600
# Abrir DevTools en la ventana Chrome → buscar [aria-live], jsname de captions
```

---

## Instalación en Linux (Ubuntu server)

```bash
# Dependencias del sistema
sudo apt install -y xvfb libnss3 libatk1.0-0 libatk-bridge2.0-0 \
  libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 \
  libxfixes3 libxrandr2 libgbm1 libasound2

# Python
python3 -m venv .venv
source .venv/bin/activate
pip install playwright filelock edge-tts anthropic playwright-stealth tomli

# Chromium de Playwright (si no hay Chrome instalado)
playwright install chromium
playwright install-deps chromium

# Xvfb se inicia automáticamente cuando headed=True y no hay DISPLAY
```

En Linux, `headed` también es `True` por defecto pero se autogestiona con Xvfb. No requiere escritorio.

---

## Integración con Hermes

El plugin se registra en `__init__.py`:
```python
def register_tools(registry):    # 6 tools: meet_join, meet_status, meet_transcript,
                                  #          meet_leave, meet_say, meet_summarize
def register_hooks(registry):    # hook: on_meeting_done → auto-resume agent
def register_cli(subparsers):    # comandos CLI: join, status, transcript, leave, say,
                                  #               summarize, config, check, auth
```

Instalación como plugin:
```bash
# En el directorio de plugins de Hermes
ln -s /ruta/a/MEETHERMES hermes/plugins/google_meet_v2
# o copiar directamente
```

---

## Variables de entorno útiles

| Variable | Descripción | Ejemplo |
|----------|-------------|---------|
| `HERMES_HOME` | Directorio base de Hermes | `~/.hermes` |
| `MEET_GUEST_NAME` | Nombre del bot en la reunión | `"Verlina"` |
| `MEET_LANG` | Idioma de captions BCP-47 | `"es-419"` |
| `MEET_MODE` | `transcribe` o `realtime` | `"transcribe"` |
| `MEET_DURATION` | Duración máxima en segundos | `7200` |
| `ANTHROPIC_API_KEY` | Para `meet_summarize` | `sk-ant-...` |
