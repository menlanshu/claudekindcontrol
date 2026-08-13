import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from werkzeug.serving import make_server

from cck.server import COOKIE, create_app


@pytest.fixture
def app(cfg):
    application = create_app(cfg)
    yield application
    application.extensions["cck"]["watcher"].stop()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def live(app, cfg):
    """A real threaded server, needed to exercise a held request."""
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode()


def post_json(url, payload, headers=None, timeout=30):
    body = json.dumps(payload).encode()
    head = {"Content-Type": "application/json"}
    head.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=head)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode()


# ------------------------------------------------------------------- auth --


def test_unauthenticated_pages_are_refused(client):
    assert client.get("/").status_code == 403
    assert client.get("/s/anything").status_code == 403


def test_key_in_url_sets_cookie_and_redirects_without_it(client, cfg):
    resp = client.get(f"/?k={cfg.token}")
    assert resp.status_code == 302
    # The secret must not survive in the address bar, but other args should.
    assert resp.headers["Location"] == "/"
    assert COOKIE in resp.headers["Set-Cookie"]
    assert client.get("/").status_code == 200


def test_key_redirect_preserves_other_args(client, cfg):
    resp = client.get(f"/s/x?p=2&k={cfg.token}")
    assert resp.headers["Location"] == "/s/x?p=2"


def test_wrong_key_is_refused(client):
    assert client.get("/?k=nope").status_code == 403


def test_health_needs_no_auth(client):
    assert client.get("/health").status_code == 200


def test_pages_are_never_cached(client, cfg):
    client.get(f"/?k={cfg.token}")
    assert "no-store" in client.get("/").headers["Cache-Control"]


def test_hooks_require_the_token_header(client):
    assert client.post("/hook/stop", json={}).status_code == 403
    ok = client.post("/hook/stop", json={}, headers={"X-CCK-Token": "test-token-abc"})
    assert ok.status_code == 200


def test_hooks_refuse_non_loopback_callers(client):
    resp = client.post(
        "/hook/stop",
        json={},
        headers={"X-CCK-Token": "test-token-abc"},
        environ_overrides={"REMOTE_ADDR": "192.168.1.50"},
    )
    assert resp.status_code == 403


# -------------------------------------------------------------- rendering --


def test_dashboard_lists_the_session(client, cfg):
    client.get(f"/?k={cfg.token}")
    body = client.get("/").get_data(as_text=True)
    assert "demo" in body and "add a test" in body


def test_session_view_paginates_and_collapses(client, cfg, transcript):
    client.get(f"/?k={cfg.token}")
    # Page 0 is the newest page, which here is the tail of tool activity.
    newest = client.get(f"/s/{transcript.stem}").get_data(as_text=True)
    assert "pytest -q" in newest and "1 passed" in newest
    assert "p1/2" in newest

    older = client.get(f"/s/{transcript.stem}?p=1").get_data(as_text=True)
    assert "Claude" in older and "You" in older
    # Thinking is collapsed to a link until asked for.
    assert "thinking" in older and "pondering deeply" not in older
    expanded = client.get(f"/s/{transcript.stem}?p=1&x=a2-0").get_data(as_text=True)
    assert "pondering deeply" in expanded


def test_session_page_works_without_javascript(client, cfg, transcript):
    client.get(f"/?k={cfg.token}")
    body = client.get(f"/s/{transcript.stem}").get_data(as_text=True)
    # Every navigation must be a plain link or form, never a script handler.
    assert "onclick" not in body
    assert 'http-equiv="refresh"' in body


def test_missing_session_is_a_message_not_a_crash(client, cfg):
    client.get(f"/?k={cfg.token}")
    assert client.get("/s/does-not-exist").status_code == 404


# --------------------------------------------------------------- approval --


def test_permission_hook_blocks_until_answered(live, app, cfg):
    """The core flow: Claude Code waits on the wire until the Kindle answers."""
    result = {}

    def fire():
        result["value"] = post_json(
            f"{live}/hook/permission",
            {
                "hook_event_name": "PermissionRequest",
                "tool_name": "Bash",
                "tool_input": {"command": "rm -rf /tmp/x"},
                "tool_use_id": "toolu_block",
                "session_id": "s1",
                "cwd": "/home/user/demo",
            },
            headers={"X-CCK-Token": cfg.token},
        )

    caller = threading.Thread(target=fire)
    caller.start()

    approvals = app.extensions["cck"]["approvals"]
    for _ in range(100):
        if approvals.get("toolu_block"):
            break
        time.sleep(0.01)
    assert approvals.get("toolu_block"), "request was not registered"
    assert caller.is_alive(), "hook returned instead of waiting for an answer"

    # The pending request is visible to the Kindle while it is held open.
    client = app.test_client()
    client.get(f"/?k={cfg.token}")
    dashboard = client.get("/").get_data(as_text=True)
    assert "rm -rf /tmp/x" in dashboard

    nonce = app.extensions["cck"]["nonce"]
    assert client.get(f"/approve/toolu_block?d=deny&n={nonce}").status_code == 302

    caller.join(timeout=10)
    status, body = result["value"]
    payload = json.loads(body)["hookSpecificOutput"]
    assert status == 200
    assert payload["hookEventName"] == "PermissionRequest"
    assert payload["decision"] == "deny"
    assert payload["permissionDecision"] == "deny"


def test_permission_hook_times_out_without_allowing(live, cfg):
    """No answer must mean no decision -- never an implicit allow."""
    started = time.time()
    status, body = post_json(
        f"{live}/hook/permission",
        {"tool_name": "Bash", "tool_input": {}, "tool_use_id": "toolu_timeout"},
        headers={"X-CCK-Token": cfg.token},
    )
    elapsed = time.time() - started
    assert status == 204
    assert body == ""
    assert "allow" not in body
    assert cfg.approval_hold_seconds <= elapsed < cfg.approval_hold_seconds + 5


def test_approve_link_requires_the_boot_nonce(client, app, cfg):
    client.get(f"/?k={cfg.token}")
    approvals = app.extensions["cck"]["approvals"]
    from cck.approvals import Pending

    approvals.register(Pending("t9", "s", "Bash", {"command": "ls"}))
    assert client.get("/approve/t9?d=allow&n=stale").status_code == 400
    assert approvals.get("t9").decision is None


def test_resolving_twice_is_harmless(client, app, cfg):
    client.get(f"/?k={cfg.token}")
    from cck.approvals import Pending

    approvals = app.extensions["cck"]["approvals"]
    approvals.register(Pending("t8", "s", "Bash", {"command": "ls"}))
    nonce = app.extensions["cck"]["nonce"]
    assert client.get(f"/approve/t8?d=allow&n={nonce}").status_code == 302
    assert client.get(f"/approve/t8?d=deny&n={nonce}").status_code == 302
    assert approvals.get("t8").decision == "allow"


def test_over_capacity_declines_rather_than_holding(client, app, cfg):
    from cck.approvals import Pending

    approvals = app.extensions["cck"]["approvals"]
    for i in range(cfg.max_pending_approvals):
        approvals.register(Pending(f"full{i}", "s", "Bash", {}))
    resp = client.post(
        "/hook/permission",
        json={"tool_use_id": "overflow", "tool_name": "Bash", "tool_input": {}},
        headers={"X-CCK-Token": cfg.token},
    )
    # An empty object is "no decision": the terminal prompt handles it.
    assert resp.status_code == 200 and resp.get_json() == {}


# ------------------------------------------------------------------- poll --


def test_changed_returns_immediately_when_already_behind(client, app, cfg):
    client.get(f"/?k={cfg.token}")
    app.extensions["cck"]["changes"].bump()
    started = time.time()
    resp = client.get("/api/changed?since=0")
    assert resp.get_json()["seq"] >= 1
    assert time.time() - started < 1


def test_changed_returns_immediately_when_client_is_ahead(client, app, cfg):
    # After a cckd restart the counter resets while open pages still hold a
    # larger seq. Those pages must be told to reload, not left hanging.
    client.get(f"/?k={cfg.token}")
    started = time.time()
    resp = client.get("/api/changed?since=99999")
    assert resp.get_json()["seq"] != 99999
    assert time.time() - started < 1


def test_changed_wakes_on_a_bump(client, app, cfg):
    client.get(f"/?k={cfg.token}")
    changes = app.extensions["cck"]["changes"]
    current = changes.seq
    threading.Timer(0.1, changes.bump).start()
    started = time.time()
    resp = client.get(f"/api/changed?since={current}")
    assert resp.get_json()["seq"] > current
    assert time.time() - started < 5


# ------------------------------------------------------------------ input --


def test_send_without_a_pane_reports_instead_of_failing(client, app, cfg, transcript):
    client.get(f"/?k={cfg.token}")
    nonce = app.extensions["cck"]["nonce"]
    resp = client.post(f"/s/{transcript.stem}/send", data={"text": "hi", "n": nonce})
    assert resp.status_code == 302 and "error=" in resp.headers["Location"]


def test_send_requires_the_nonce(client, cfg, transcript):
    client.get(f"/?k={cfg.token}")
    resp = client.post(f"/s/{transcript.stem}/send", data={"text": "hi", "n": "stale"})
    assert resp.status_code == 400


def test_send_reaches_tmux_when_a_pane_matches(client, app, cfg, transcript, monkeypatch):
    from cck import tmuxctl

    sent = []
    monkeypatch.setattr(
        tmuxctl, "list_panes", lambda prefix="": [tmuxctl.Pane("cck-demo", "%7", "/home/user/demo", "claude")]
    )
    monkeypatch.setattr(tmuxctl, "send_text", lambda pane, text: sent.append((pane, text)))
    client.get(f"/?k={cfg.token}")
    nonce = app.extensions["cck"]["nonce"]
    resp = client.post(f"/s/{transcript.stem}/send", data={"text": "run the tests", "n": nonce})
    assert resp.status_code == 302 and "sent=1" in resp.headers["Location"]
    assert sent == [("%7", "run the tests")]
