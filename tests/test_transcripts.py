from cck.transcripts import (
    discover_sessions,
    find_session,
    load_session,
    paginate,
    read_entries,
    summarize_tool_input,
)


def test_skips_noise_and_truncated_tail(transcript):
    entries = read_entries(transcript)
    kinds = [e.kind for e in entries]
    # The bookkeeping rows and the half-written final line contribute nothing,
    # and parsing must not raise on them.
    assert kinds == [
        "user",
        "thinking",
        "assistant",
        "tool_use",
        "tool_result",
        "tool_result",
    ]


def test_empty_thinking_blocks_are_dropped(tmp_path):
    import json
    from cck.transcripts import read_entries

    path = tmp_path / "s.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "uuid": "a",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": ""},
                        {"type": "text", "text": "hi"},
                    ]
                },
            }
        )
        + "\n"
    )
    assert [e.kind for e in read_entries(path)] == ["assistant"]


def test_entry_contents(transcript):
    entries = read_entries(transcript)
    assert entries[0].body == "add a test"
    assert entries[2].body == "Sure, **doing** it."
    assert entries[3].title == "Bash" and entries[3].body == "pytest -q"
    assert entries[4].body == "1 passed" and not entries[4].is_error
    # A tool_result whose content is a block list must flatten, not stringify.
    assert entries[5].body == "boom" and entries[5].is_error


def test_block_ids_are_unique(transcript):
    entries = read_entries(transcript)
    assert len({e.uuid for e in entries}) == len(entries)


def test_session_header(transcript):
    session = load_session(transcript)
    assert session.cwd == "/home/user/demo"
    assert session.git_branch == "main"
    assert session.project == "demo"
    assert session.title == "add a test"


def test_discover_and_find(transcript, cfg):
    sessions = discover_sessions(cfg.claude_projects_dir)
    assert len(sessions) == 1
    found = find_session(cfg.claude_projects_dir, sessions[0].session_id)
    assert found is not None and found.path == transcript


def test_find_session_rejects_traversal(cfg):
    assert find_session(cfg.claude_projects_dir, "../../etc/passwd") is None
    assert find_session(cfg.claude_projects_dir, "a/b") is None


def test_paginate_counts_back_from_newest():
    entries = list(range(10))
    page0, page, total = paginate(entries, 0, 3)
    assert (page0, page, total) == ([7, 8, 9], 0, 4)
    page1, _, _ = paginate(entries, 1, 3)
    assert page1 == [4, 5, 6]
    # The oldest page is short, and paging past the end clamps.
    last, page, _ = paginate(entries, 99, 3)
    assert last == [0] and page == 3


def test_summarize_prefers_meaningful_keys():
    assert summarize_tool_input("Bash", {"description": "d", "command": "ls"}) == "ls"
    assert summarize_tool_input("Read", {"file_path": "/tmp/x"}) == "/tmp/x"
    assert summarize_tool_input("X", {"n": 1}) == '{"n": 1}'
