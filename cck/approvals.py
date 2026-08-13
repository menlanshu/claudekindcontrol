"""Pending tool-permission approvals.

Claude Code's `PermissionRequest` hook is configured as an HTTP hook pointing
at this process. When it fires we park the request here and hold the HTTP
response open until someone taps Approve or Reject on the Kindle. Returning a
decision resolves the permission; returning nothing lets Claude Code fall back
to its normal terminal prompt.

That fallback is the reason this uses `PermissionRequest` rather than
`PreToolUse`: if the Kindle is asleep or the bridge dies, a timeout must mean
"ask in the terminal", never "allow".
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .transcripts import summarize_tool_input

ALLOW = "allow"
DENY = "deny"


@dataclass
class Pending:
    tool_use_id: str
    session_id: str
    tool_name: str
    tool_input: Any
    cwd: str = ""
    created_at: float = field(default_factory=time.time)
    event: threading.Event = field(default_factory=threading.Event)
    decision: str | None = None
    reason: str = ""

    @property
    def age_seconds(self) -> int:
        return int(time.time() - self.created_at)

    @property
    def project(self) -> str:
        return Path(self.cwd).name if self.cwd else self.session_id[:8]

    @property
    def summary(self) -> str:
        """What the user is actually being asked to approve.

        Shown in full rather than truncated: approving a command you can only
        half see is worse than a long page.
        """
        if isinstance(self.tool_input, dict):
            command = self.tool_input.get("command")
            if isinstance(command, str) and command.strip():
                return command
            file_path = self.tool_input.get("file_path")
            if isinstance(file_path, str) and file_path.strip():
                extra = self.tool_input.get("old_string") or self.tool_input.get("content")
                if isinstance(extra, str) and extra.strip():
                    return f"{file_path}\n\n{extra[:600]}"
                return file_path
        return summarize_tool_input(self.tool_name, self.tool_input)


class ApprovalRegistry:
    def __init__(self, max_pending: int = 16, on_change: Callable[[], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}
        self._max = max_pending
        self._on_change = on_change or (lambda: None)

    def register(self, pending: Pending) -> bool:
        """Track a new request. False means we are at capacity and the caller
        should decline to answer, leaving the terminal prompt to handle it."""
        with self._lock:
            if len(self._pending) >= self._max:
                return False
            self._pending[pending.tool_use_id] = pending
        self._on_change()
        return True

    def get(self, tool_use_id: str) -> Pending | None:
        with self._lock:
            return self._pending.get(tool_use_id)

    def list(self) -> list[Pending]:
        with self._lock:
            items = list(self._pending.values())
        items.sort(key=lambda p: p.created_at)
        return items

    def resolve(self, tool_use_id: str, decision: str, reason: str = "") -> bool:
        """Record a decision and wake the held hook request.

        False means there was nothing to resolve -- an already-answered or
        expired request, which is what a double-tap on the Kindle looks like.
        """
        if decision not in (ALLOW, DENY):
            return False
        with self._lock:
            pending = self._pending.get(tool_use_id)
            if pending is None or pending.decision is not None:
                return False
            pending.decision = decision
            pending.reason = reason
        pending.event.set()
        self._on_change()
        return True

    def wait(self, pending: Pending, timeout: float) -> str | None:
        """Block until the request is answered. None means it timed out."""
        pending.event.wait(timeout)
        return pending.decision

    def discard(self, tool_use_id: str) -> None:
        with self._lock:
            self._pending.pop(tool_use_id, None)
        self._on_change()
