import threading
import time

from cck.approvals import ALLOW, DENY, ApprovalRegistry, Pending


def make(tool_use_id="t1", **kw):
    kw.setdefault("session_id", "s1")
    kw.setdefault("tool_name", "Bash")
    kw.setdefault("tool_input", {"command": "rm -rf /tmp/x"})
    return Pending(tool_use_id=tool_use_id, **kw)


def test_wait_returns_decision_and_reason():
    registry = ApprovalRegistry()
    pending = make()
    assert registry.register(pending)
    threading.Timer(0.05, lambda: registry.resolve("t1", DENY, "not that")).start()
    assert registry.wait(pending, 5) == DENY
    assert pending.reason == "not that"


def test_wait_times_out_without_a_decision():
    # The timeout path is the safety property: no answer must mean no
    # decision, so Claude Code falls back to the terminal prompt.
    registry = ApprovalRegistry()
    pending = make()
    registry.register(pending)
    started = time.time()
    assert registry.wait(pending, 0.2) is None
    assert 0.15 < time.time() - started < 2


def test_resolve_is_single_shot():
    registry = ApprovalRegistry()
    registry.register(make())
    assert registry.resolve("t1", ALLOW) is True
    assert registry.resolve("t1", DENY) is False  # a double tap changes nothing
    assert registry.resolve("nope", ALLOW) is False


def test_resolve_rejects_unknown_decisions():
    registry = ApprovalRegistry()
    registry.register(make())
    assert registry.resolve("t1", "maybe") is False


def test_capacity_is_bounded():
    registry = ApprovalRegistry(max_pending=2)
    assert registry.register(make("a"))
    assert registry.register(make("b"))
    assert registry.register(make("c")) is False
    registry.discard("a")
    assert registry.register(make("c"))


def test_change_callback_fires_on_register_and_resolve():
    bumps = []
    registry = ApprovalRegistry(on_change=lambda: bumps.append(1))
    registry.register(make())
    registry.resolve("t1", ALLOW)
    assert len(bumps) == 2


def test_summary_shows_full_command_and_edit_target():
    assert make().summary == "rm -rf /tmp/x"
    edit = make(tool_input={"file_path": "/a/b.py", "old_string": "xyz"})
    assert edit.summary.startswith("/a/b.py")
    assert "xyz" in edit.summary
