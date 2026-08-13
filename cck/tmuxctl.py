"""Send keystrokes into the tmux pane running a Claude Code session.

Reading a transcript and answering a permission prompt both work without
touching the terminal. Typing a new prompt does not: the Claude Code TUI owns
stdin, so the only reliable way in is to write to the pane it is running in.
That is why `bin/cck` starts sessions inside a named tmux session.

Everything sent through here is sanitized first. Text arriving from a browser
form goes straight into a terminal, so an escape sequence in it would be a
terminal-injection bug, not a formatting quirk.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

# tmux pane ids look like "%3". Validating the shape keeps a crafted id from
# turning into a tmux option, even though we never invoke a shell.
PANE_ID = re.compile(r"^%\d+$")

# Deliberately small. Anything outside this list is rejected rather than
# forwarded: key names are tmux syntax, not user data.
ALLOWED_KEYS = ("Escape", "Enter", "BSpace", "S-Tab", "Up", "Down", "1", "2", "3")

_FIELDS = "#{session_name}\t#{pane_id}\t#{pane_current_path}\t#{pane_current_command}"


class TmuxError(RuntimeError):
    pass


@dataclass
class Pane:
    session_name: str
    pane_id: str
    cwd: str
    command: str


def available() -> bool:
    return shutil.which("tmux") is not None


def _tmux(*args: str, timeout: float = 5.0) -> str:
    if not available():
        raise TmuxError("tmux is not installed")
    try:
        proc = subprocess.run(
            ["tmux", *args], capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as exc:
        raise TmuxError("tmux timed out") from exc
    if proc.returncode != 0:
        raise TmuxError((proc.stderr or "tmux failed").strip())
    return proc.stdout


def list_panes(prefix: str = "") -> list[Pane]:
    """Panes in cck-managed tmux sessions. Empty when no server is running."""
    try:
        out = _tmux("list-panes", "-a", "-F", _FIELDS)
    except TmuxError:
        return []  # no tmux server yet is the normal case, not an error
    panes = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 4:
            continue
        pane = Pane(*parts)
        if prefix and not pane.session_name.startswith(prefix):
            continue
        panes.append(pane)
    return panes


def find_pane_for_cwd(panes: list[Pane], cwd: str) -> Pane | None:
    """Match a transcript's cwd to a pane. Exact match wins over a prefix."""
    if not cwd:
        return None
    target = Path(cwd)
    for pane in panes:
        if pane.cwd == cwd:
            return pane
    for pane in panes:
        try:
            if target.is_relative_to(Path(pane.cwd)):
                return pane
        except (ValueError, OSError):
            continue
    return None


def sanitize_text(text: str, max_chars: int) -> str:
    """Make browser-supplied text safe to type into a terminal.

    Raises ValueError rather than silently mangling: a reply that gets quietly
    rewritten is worse than one that is refused with a reason.
    """
    if text is None:
        raise ValueError("empty message")
    # Newlines submit in the Claude TUI, so a pasted multi-line reply would
    # fire off a half-written prompt. Fold them into spaces instead.
    folded = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    folded = folded.replace("\t", " ").strip()
    if not folded:
        raise ValueError("empty message")
    if len(folded) > max_chars:
        raise ValueError(f"message too long ({len(folded)} > {max_chars} chars)")
    for ch in folded:
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            raise ValueError("message contains control characters")
    return folded


def send_text(pane_id: str, text: str) -> None:
    """Type text into a pane and submit it.

    The text and the Enter must be two separate calls. Sending them together
    trips the TUI's paste handling and the prompt arrives mangled or unsent.
    """
    if not PANE_ID.match(pane_id):
        raise TmuxError(f"bad pane id {pane_id!r}")
    _tmux("send-keys", "-t", pane_id, "-l", "--", text)
    time.sleep(0.15)
    _tmux("send-keys", "-t", pane_id, "Enter")


def send_key(pane_id: str, key: str) -> None:
    if not PANE_ID.match(pane_id):
        raise TmuxError(f"bad pane id {pane_id!r}")
    if key not in ALLOWED_KEYS:
        raise TmuxError(f"key {key!r} is not allowed")
    _tmux("send-keys", "-t", pane_id, key)
