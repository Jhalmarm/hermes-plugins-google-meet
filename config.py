"""
Configuration loader for google_meet_v2.

Priority (highest → lowest):
  1. Environment variables  (MEET_GUEST_NAME, MEET_CONSENT_MESSAGE, etc.)
  2. config.toml in HERMES_HOME (~/.hermes/workspace/meetings/config.toml)
  3. config.toml in the plugin directory (next to this file)
  4. Hardcoded defaults

Usage:
    from config import cfg
    print(cfg.guest_name)   # → "Hermes" (or whatever is configured)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


_DEFAULTS: dict[str, Any] = {
    "guest_name": "Hermes",
    "consent_message": "DEFAULT",
    "default_mode": "transcribe",
    "default_duration": 7200,
    "caption_language": "es-419",
}

# Environment variable names that map to config keys
_ENV_MAP = {
    "MEET_GUEST_NAME":      "guest_name",
    "MEET_CONSENT_MESSAGE": "consent_message",
    "MEET_MODE":            "default_mode",
    "MEET_DURATION":        "default_duration",
    "MEET_LANG":            "caption_language",
}


def _load_toml(path: Path) -> dict:
    """Load a TOML file. Returns empty dict if missing or unreadable."""
    if not path.exists():
        return {}
    try:
        try:
            import tomllib                         # Python 3.11+
            return tomllib.loads(path.read_text(encoding="utf-8")).get("meet", {})
        except ImportError:
            import tomli                           # pip install tomli (3.10 fallback)
            return tomli.loads(path.read_text(encoding="utf-8")).get("meet", {})
    except Exception:
        return {}


def _find_config_files() -> list[Path]:
    paths = []
    # 1. Plugin directory (dev / local override)
    paths.append(Path(__file__).parent / "config.toml")
    # 2. HERMES_HOME user config (takes precedence over plugin default)
    hermes_home = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
    paths.append(hermes_home / "workspace" / "meetings" / "config.toml")
    return paths


class _Config:
    """Merged configuration from all sources."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = dict(_DEFAULTS)

        # Layer 1: TOML files (plugin dir first, then HERMES_HOME overrides)
        for path in _find_config_files():
            for k, v in _load_toml(path).items():
                if k in self._data:
                    self._data[k] = v

        # Layer 2: environment variables (highest priority)
        for env_key, cfg_key in _ENV_MAP.items():
            val = os.environ.get(env_key)
            if val is not None:
                if cfg_key == "default_duration":
                    try:
                        self._data[cfg_key] = int(val)
                    except ValueError:
                        pass
                else:
                    self._data[cfg_key] = val

    @property
    def guest_name(self) -> str:
        return str(self._data["guest_name"])

    @property
    def consent_message(self) -> str:
        return str(self._data["consent_message"])

    @property
    def default_mode(self) -> str:
        return str(self._data["default_mode"])

    @property
    def default_duration(self) -> int:
        return int(self._data["default_duration"])

    @property
    def caption_language(self) -> str:
        return str(self._data["caption_language"])

    def __repr__(self) -> str:
        return f"Config({self._data})"


# Singleton — import and use directly: `from config import cfg`
cfg = _Config()
