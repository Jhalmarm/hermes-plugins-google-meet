"""
google_meet_v2 — Hermes plugin entry point.

Registers tools, hooks, and CLI commands with the Hermes plugin loader.
Compatible with the standard Hermes plugin interface.
"""

from __future__ import annotations

from tools import TOOLS


def register_tools(registry) -> None:
    """Register meet_* tools with the Hermes tool registry."""
    for name, fn in TOOLS.items():
        registry.register(name, fn)


def register_hooks(bus) -> None:
    """Cleanup hook: leave any active meeting when the agent session ends."""
    @bus.on("session_end")
    def _on_session_end(**_kwargs):
        try:
            import process_manager as pm
            s = pm.status()
            if s.get("running"):
                pm.stop(reason="session_ended")
        except Exception:
            pass


def register_cli(subparsers) -> None:
    """Register 'hermes meet' CLI subcommands."""
    from cli import register_meet_cli
    register_meet_cli(subparsers)
