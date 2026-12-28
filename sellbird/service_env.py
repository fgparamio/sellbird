"""The brain settings the background service runs with, for commands typed by hand.

A macOS LaunchAgent can carry the Claude endpoint, token and model in its own
environment (a bridge or gateway). A command run from a terminal does not get
them, and with only ``ANTHROPIC_MODEL`` in ``.env`` Claude refuses the model.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

from dotenv import dotenv_values

# Any of these means the person chose their own brain: never mix in another's.
_OWN = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")


def _as_the_service_runs_it(args: list, env: dict) -> dict:
    """A ``sh -c '...; exec "$@"'`` wrapper may refresh the token at start: run
    it the same way, with ``env`` as the command, and read what it exports."""
    if len(args) < 4 or args[:2] != ["/bin/sh", "-c"]:
        return env
    try:
        out = subprocess.run([*args[:3], "sh", "/usr/bin/env", "-0"], env={**os.environ, **env},
                             capture_output=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return env
    return dict(p.split("=", 1) for p in out.decode("utf-8", "replace").split("\0") if "=" in p)


def load_service_env(home: Path, agents: Path | None = None, environ=None) -> str:
    """Put the service's ``ANTHROPIC_*`` settings in ``environ``; return the
    file they came from, or "" when nothing was added."""
    environ = os.environ if environ is None else environ
    dotenv = dotenv_values(Path(home) / ".env")
    if any(environ.get(k) or dotenv.get(k) for k in _OWN):
        return ""
    agents = agents or Path.home() / "Library" / "LaunchAgents"
    for path in sorted(agents.glob("*.plist")):
        try:
            service = plistlib.loads(path.read_bytes())
            env = {str(k): str(v) for k, v in service["EnvironmentVariables"].items()}
            if Path(env["SELLBIRD_HOME"]).resolve() != Path(home).resolve() \
                    or not env.get("ANTHROPIC_BASE_URL"):
                continue
        except Exception:
            continue  # unreadable or someone else's: not a Sellbird service
        env = _as_the_service_runs_it(list(service.get("ProgramArguments") or []), env)
        environ.update({k: v for k, v in env.items() if k.startswith("ANTHROPIC_") and v})
        return str(path)
    return ""


def model_hint() -> str:
    """What to add to a Claude error when a model is set without its endpoint."""
    model = os.environ.get("ANTHROPIC_MODEL", "")
    if not model or os.environ.get("ANTHROPIC_BASE_URL"):
        return ""
    return (f" (ANTHROPIC_MODEL={model} is set, from your shell or .env, but ANTHROPIC_BASE_URL "
            "is not. Brain settings come from the environment, .env, or the background "
            "service that runs this folder; set ANTHROPIC_BASE_URL and its token.)")
