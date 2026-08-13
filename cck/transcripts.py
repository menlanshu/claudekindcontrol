"""Read Claude Code session transcripts.

Claude Code appends one JSON object per line to
``~/.claude/projects/<slug>/<session-uuid>.jsonl``. Nothing here writes to
those files, and every parse is defensive: the file is being appended to
while we read it, so the final line is routinely a partial write.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# Rows that carry no conversation content. `attachment` rows are hook output
# and system notices; `queue-operation` and `last-prompt` are bookkeeping.
SKIP_TYPES = {"queue-operation", "last-prompt", "attachment", "summary"}

# Never read more than this from the tail of a transcript. Long sessions run
# to many megabytes and the Kindle only ever displays the recent end of one.
MAX_READ_BYTES = 4 * 1024 * 1024

TOOL_SUMMARY_KEYS = (
    "command",
    "file_path",
    "path",
    "pattern",
    "url",
    "description",
    "prompt",
    "query",
)


@dataclass
class Entry:
    """One displayable line of conversation."""

    kind: str  # user | assistant | thinking | tool_use | tool_result
    uuid: str
    timestamp: str
    title: str = ""
    body: str = ""
    is_error: bool = False
    tool_name: str = ""


@dataclass
class Session:
    session_id: str
    path: Path
    slug: str = ""
    cwd: str = ""
    git_branch: str = ""
    mtime: float = 0.0
    title: str = ""
    entry_count: int = 0
    status: str = ""  # set from Notification/Stop hooks, not the transcript
    extra: dict[str, Any] = field(default_factory=dict)

    def is_live(self, window: int) -> bool:
        return (time.time() - self.mtime) < window

    @property
    def project(self) -> str:
        return Path(self.cwd).name if self.cwd else self.slug


def _iter_rows(path: Path) -> Iterable[dict]:
    """Yield parsed rows, skipping any line that does not parse."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > MAX_READ_BYTES:
            fh.seek(size - MAX_READ_BYTES)
            fh.readline()  # discard the partial line we landed in the middle of
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue  # truncated tail or a partially flushed write
            if isinstance(row, dict):
                yield row


def _text_of(content: Any) -> str:
    """Flatten a tool_result content field, which may be str or block list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for block in content:
            if isinstance(block, dict):
                out.append(block.get("text") or block.get("content") or "")
            elif isinstance(block, str):
                out.append(block)
        return "\n".join(str(o) for o in out if o)
    if content is None:
        return ""
    return str(content)


def summarize_tool_input(tool_name: str, tool_input: Any) -> str:
    """A one-line gist of a tool call, chosen per tool."""
    if not isinstance(tool_input, dict):
        return _text_of(tool_input)
    for key in TOOL_SUMMARY_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for value in tool_input.values():
        if isinstance(value, str) and value.strip():
            return value.strip()
    return json.dumps(tool_input, ensure_ascii=False)


def _entries_from_row(row: dict) -> list[Entry]:
    row_type = row.get("type")
    if row_type in SKIP_TYPES:
        return []
    uuid = row.get("uuid") or ""
    ts = row.get("timestamp") or ""
    message = row.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")

    if row_type == "user" and isinstance(content, str):
        if not content.strip():
            return []
        return [Entry(kind="user", uuid=uuid, timestamp=ts, body=content)]

    if not isinstance(content, list):
        return []

    out: list[Entry] = []
    for i, block in enumerate(content):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        # Blocks share their row's uuid, so disambiguate for expand links.
        block_id = f"{uuid}-{i}"
        if btype == "text":
            text = block.get("text") or ""
            if text.strip():
                out.append(Entry("assistant", block_id, ts, body=text))
        elif btype == "thinking":
            text = block.get("thinking") or block.get("text") or ""
            # Redacted thinking arrives as an empty block; a "show" link that
            # reveals nothing is just noise on a small screen.
            if text.strip():
                out.append(Entry("thinking", block_id, ts, body=text))
        elif btype == "tool_use":
            name = block.get("name") or "tool"
            out.append(
                Entry(
                    "tool_use",
                    block_id,
                    ts,
                    title=name,
                    body=summarize_tool_input(name, block.get("input")),
                    tool_name=name,
                )
            )
        elif btype == "tool_result":
            out.append(
                Entry(
                    "tool_result",
                    block_id,
                    ts,
                    body=_text_of(block.get("content")),
                    is_error=bool(block.get("is_error")),
                )
            )
    return out


def read_entries(path: Path) -> list[Entry]:
    """All displayable entries in a transcript, oldest first."""
    entries: list[Entry] = []
    for row in _iter_rows(path):
        entries.extend(_entries_from_row(row))
    return entries


def load_session(path: Path) -> Session | None:
    """Build a Session header without rendering the whole conversation."""
    try:
        stat = path.stat()
    except OSError:
        return None
    session = Session(session_id=path.stem, path=path, mtime=stat.st_mtime)
    count = 0
    for row in _iter_rows(path):
        count += 1
        # These fields repeat on every row; the newest value wins.
        for key, attr in (
            ("cwd", "cwd"),
            ("gitBranch", "git_branch"),
            ("slug", "slug"),
            ("sessionId", "session_id"),
        ):
            value = row.get(key)
            if isinstance(value, str) and value:
                setattr(session, attr, value)
        if not session.title and row.get("type") == "user":
            message = row.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                session.title = " ".join(message["content"].split())[:90]
    session.entry_count = count
    if not session.title:
        session.title = "(no prompt yet)"
    return session


def discover_sessions(projects_dir: Path) -> list[Session]:
    """Every known session, most recently active first."""
    if not projects_dir.is_dir():
        return []
    sessions = []
    for path in projects_dir.glob("*/*.jsonl"):
        session = load_session(path)
        if session is not None:
            sessions.append(session)
    sessions.sort(key=lambda s: s.mtime, reverse=True)
    return sessions


def find_session(projects_dir: Path, session_id: str) -> Session | None:
    """Look up one session by id, without parsing all the others."""
    # Guard against a crafted id escaping the projects directory.
    if "/" in session_id or "\\" in session_id or ".." in session_id:
        return None
    for path in projects_dir.glob(f"*/{session_id}.jsonl"):
        return load_session(path)
    return None


def paginate(entries: list[Entry], page: int, page_size: int) -> tuple[list[Entry], int, int]:
    """Slice entries into pages, page 0 being the *newest*.

    Returns (entries_for_page, page, total_pages). Paging back through history
    increases the page number, which matches how the Kindle's Prev/Next reads.
    """
    total = max(1, -(-len(entries) // page_size))  # ceil
    page = max(0, min(page, total - 1))
    end = len(entries) - page * page_size
    start = max(0, end - page_size)
    return entries[start:end], page, total
