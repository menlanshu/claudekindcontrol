"""Shared in-process state: the change counter and per-session status.

The change counter is what lets the Kindle sit idle without repainting. Pages
long-poll it and reload only when it moves, so the e-ink refreshes when
something actually happened rather than on a timer.
"""

from __future__ import annotations

import threading
import time


class ChangeCounter:
    """A monotonic counter that callers can block on until it advances."""

    def __init__(self) -> None:
        self._seq = 0
        self._cond = threading.Condition()

    @property
    def seq(self) -> int:
        with self._cond:
            return self._seq

    def bump(self) -> int:
        with self._cond:
            self._seq += 1
            self._cond.notify_all()
            return self._seq

    def wait_for(self, since: int, timeout: float) -> int:
        """Block until the counter differs from `since`, or until timeout.

        Compared for inequality rather than growth on purpose: restarting the
        server resets the counter, and a page still holding a larger seq from
        the previous run has to be told to reload rather than waiting forever
        for the count to climb back past it.
        """
        with self._cond:
            if self._seq == since:
                self._cond.wait_for(lambda: self._seq != since, timeout)
            return self._seq


class SessionStatus:
    """Last known status per session id, fed by Notification and Stop hooks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status: dict[str, tuple[str, float]] = {}

    def set(self, session_id: str, status: str) -> None:
        if not session_id:
            return
        with self._lock:
            self._status[session_id] = (status, time.time())

    def get(self, session_id: str) -> str:
        with self._lock:
            entry = self._status.get(session_id)
        if not entry:
            return ""
        status, when = entry
        # A status older than a few minutes is stale enough to mislead.
        return status if (time.time() - when) < 300 else ""
