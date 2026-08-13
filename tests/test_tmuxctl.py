import pytest

from cck import tmuxctl
from cck.tmuxctl import Pane, TmuxError, find_pane_for_cwd, sanitize_text


@pytest.mark.parametrize("bad", ["", "   ", "\n\n", "hi\x1b[31m", "bell\x07", "del\x7f"])
def test_sanitize_rejects_empty_and_control_chars(bad):
    # An escape sequence typed into a pane is terminal injection, not text.
    with pytest.raises(ValueError):
        sanitize_text(bad, 100)


def test_sanitize_rejects_overlong():
    with pytest.raises(ValueError):
        sanitize_text("x" * 101, 100)


def test_sanitize_folds_newlines():
    # Enter submits in the TUI, so a multi-line reply must not carry newlines.
    assert sanitize_text("one\r\ntwo\nthree\tfour", 100) == "one two three four"


def test_send_text_sends_body_and_enter_separately(monkeypatch):
    calls = []
    monkeypatch.setattr(tmuxctl, "_tmux", lambda *a, **k: calls.append(a) or "")
    monkeypatch.setattr(tmuxctl.time, "sleep", lambda _: None)
    tmuxctl.send_text("%3", "hello there")
    assert calls == [
        ("send-keys", "-t", "%3", "-l", "--", "hello there"),
        ("send-keys", "-t", "%3", "Enter"),
    ]


def test_send_rejects_bad_pane_id(monkeypatch):
    monkeypatch.setattr(tmuxctl, "_tmux", lambda *a, **k: "")
    for pane in ("3", "; rm -rf /", "%3; x", ""):
        with pytest.raises(TmuxError):
            tmuxctl.send_text(pane, "hi")


def test_send_key_allow_list(monkeypatch):
    sent = []
    monkeypatch.setattr(tmuxctl, "_tmux", lambda *a, **k: sent.append(a) or "")
    tmuxctl.send_key("%1", "Escape")
    assert sent == [("send-keys", "-t", "%1", "Escape")]
    for key in ("C-c", "kill-session", "q"):
        with pytest.raises(TmuxError):
            tmuxctl.send_key("%1", key)


def test_find_pane_prefers_exact_then_parent():
    panes = [
        Pane("cck-a", "%1", "/home/user/other", "claude"),
        Pane("cck-b", "%2", "/home/user/proj", "claude"),
    ]
    assert find_pane_for_cwd(panes, "/home/user/proj").pane_id == "%2"
    assert find_pane_for_cwd(panes, "/home/user/proj/sub").pane_id == "%2"
    assert find_pane_for_cwd(panes, "/elsewhere") is None
    assert find_pane_for_cwd(panes, "") is None
