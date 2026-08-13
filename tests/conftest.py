import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cck.config import Config  # noqa: E402


def _row(**kw):
    return json.dumps(kw)


@pytest.fixture
def transcript(tmp_path):
    """A transcript covering every row shape, ending in a truncated write."""
    project = tmp_path / "projects" / "-home-user-demo"
    project.mkdir(parents=True)
    path = project / "11111111-2222-3333-4444-555555555555.jsonl"
    lines = [
        _row(type="queue-operation", operation="enqueue", content="ignored"),
        _row(
            type="user",
            uuid="u1",
            timestamp="2026-08-13T10:00:00Z",
            cwd="/home/user/demo",
            gitBranch="main",
            slug="demo",
            sessionId="11111111-2222-3333-4444-555555555555",
            message={"role": "user", "content": "add a test"},
        ),
        _row(
            type="attachment",
            uuid="a1",
            attachment={"type": "noise"},
            message={"content": "system noise"},
        ),
        _row(
            type="assistant",
            uuid="a2",
            timestamp="2026-08-13T10:00:01Z",
            message={
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "pondering deeply"},
                    {"type": "text", "text": "Sure, **doing** it."},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}},
                ],
            },
        ),
        _row(
            type="user",
            uuid="u2",
            timestamp="2026-08-13T10:00:02Z",
            message={
                "role": "user",
                "content": [
                    {"type": "tool_result", "content": "1 passed", "is_error": False}
                ],
            },
        ),
        _row(
            type="user",
            uuid="u3",
            message={
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "content": [{"type": "text", "text": "boom"}],
                        "is_error": True,
                    }
                ],
            },
        ),
        _row(type="last-prompt", content="ignored"),
        '{"type":"assistant","uuid":"trunc","message":{"content":[{"type":"te',
    ]
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture
def cfg(tmp_path, transcript, monkeypatch):
    monkeypatch.setenv("CCK_PROJECTS_DIR", str(tmp_path / "projects"))
    return Config(token="test-token-abc", page_size=3, approval_hold_seconds=2)
