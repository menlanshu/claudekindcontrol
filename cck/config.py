"""Configuration: a single TOML file at ~/.config/cck/config.toml.

Created on first run with a freshly generated shared secret and mode 0600.
Reading uses the stdlib tomllib; writing is done by hand so that cck has no
dependency beyond Flask.
"""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

# Claude Code's `http` hooks default to a 600s timeout. We must return before
# that or the hook is cancelled and our answer is discarded.
HOOK_TIMEOUT_SECONDS = 600


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / "cck" / "config.toml"


@dataclass
class Config:
    port: int = 8377
    bind: str = "0.0.0.0"
    token: str = ""
    tmux_prefix: str = "cck-"
    # Held-request budget for a pending approval. Must stay under
    # HOOK_TIMEOUT_SECONDS with enough margin for the response to travel back.
    approval_hold_seconds: int = 570
    # Entries shown per page in the transcript view. The Kindle repaints the
    # whole screen per page turn, so keep pages small enough to render fast.
    page_size: int = 12
    # Guard against a runaway session filling memory with held threads.
    max_pending_approvals: int = 16
    # Seconds of transcript inactivity after which a session is not "live".
    live_window_seconds: int = 90
    # Longest reply that may be typed into a pane.
    max_reply_chars: int = 4000
    # Fallback <meta http-equiv="refresh"> interval, used when JS is off.
    meta_refresh_seconds: int = 45
    # Always-on safety refresh, in case JS is on but the long poll is wedged.
    # Kept long: every refresh is a full-screen e-ink repaint.
    safety_refresh_seconds: int = 300
    # How long /api/changed holds a long-poll open before answering.
    poll_hold_seconds: int = 25

    @property
    def claude_projects_dir(self) -> Path:
        override = os.environ.get("CCK_PROJECTS_DIR")
        if override:
            return Path(override)
        return Path.home() / ".claude" / "projects"


def _render_toml(cfg: Config) -> str:
    lines = [
        "# cck - Claude Kindle Control",
        "# The token is the only thing standing between your LAN and the",
        "# ability to approve tool calls in your sessions. Keep this file 0600.",
        "",
    ]
    for f in fields(cfg):
        value = getattr(cfg, f.name)
        rendered = f'"{value}"' if isinstance(value, str) else str(value)
        lines.append(f"{f.name} = {rendered}")
    return "\n".join(lines) + "\n"


def load(create: bool = True) -> Config:
    """Load the config, generating it with a fresh token on first run."""
    path = config_path()
    if not path.exists():
        if not create:
            raise FileNotFoundError(path)
        cfg = Config(token=secrets.token_urlsafe(24))
        path.parent.mkdir(parents=True, exist_ok=True)
        # Create with 0600 from the outset rather than chmod-ing after the
        # token has already been written to a world-readable file.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(_render_toml(cfg))
        return cfg

    with path.open("rb") as fh:
        data = tomllib.load(fh)
    known = {f.name for f in fields(Config)}
    cfg = Config(**{k: v for k, v in data.items() if k in known})
    if not cfg.token:
        raise ValueError(f"{path} has no token; delete it to regenerate")
    if cfg.approval_hold_seconds >= HOOK_TIMEOUT_SECONDS:
        raise ValueError(
            f"approval_hold_seconds ({cfg.approval_hold_seconds}) must be under "
            f"the {HOOK_TIMEOUT_SECONDS}s hook timeout"
        )
    return cfg
