"""The Flask application: Kindle-facing pages plus Claude Code hook endpoints.

Two very different clients talk to this server:

* the Kindle, over the LAN, authenticated by a shared token in a cookie;
* Claude Code itself, over loopback, authenticated by a header.

Everything rendered for the Kindle is server-side HTML that works with
JavaScript switched off, because the device's experimental browser cannot be
relied on for anything more.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
)

from . import __version__, tmuxctl
from .approvals import ALLOW, DENY, ApprovalRegistry, Pending
from .config import Config
from .markdown_lite import render as render_markdown
from .state import ChangeCounter, SessionStatus
from .transcripts import discover_sessions, find_session, paginate, read_entries

COOKIE = "cck_token"
COOKIE_MAX_AGE = 365 * 24 * 3600
LOOPBACK = {"127.0.0.1", "::1", "localhost"}

# Collapsed lengths in the transcript view. Long enough to recognise a call,
# short enough that a page turn stays fast on e-ink.
TOOL_USE_CHARS = 240
TOOL_RESULT_CHARS = 320

NOTIFY_STATUS = {
    "permission_prompt": "waiting on you",
    "idle_prompt": "idle",
    "agent_needs_input": "needs you",
    "agent_completed": "done",
    "elicitation_dialog": "needs you",
}


def _ago(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


class TranscriptWatcher(threading.Thread):
    """Poll transcript mtimes and bump the change counter when one moves.

    Polling rather than inotify: it is a handful of stats every few seconds,
    and it behaves the same on WSL2, macOS and a network mount.
    """

    daemon = True

    def __init__(self, projects_dir: Path, changes: ChangeCounter, interval: float = 3.0):
        super().__init__(name="cck-watcher")
        self._dir = projects_dir
        self._changes = changes
        self._interval = interval
        self._stop = threading.Event()

    def _snapshot(self) -> dict[str, float]:
        snap = {}
        try:
            for path in self._dir.glob("*/*.jsonl"):
                try:
                    snap[str(path)] = path.stat().st_mtime
                except OSError:
                    continue
        except OSError:
            pass
        return snap

    def run(self) -> None:
        previous = self._snapshot()
        while not self._stop.wait(self._interval):
            current = self._snapshot()
            if current != previous:
                previous = current
                self._changes.bump()

    def stop(self) -> None:
        self._stop.set()


def create_app(cfg: Config) -> Flask:
    app = Flask(__name__)
    app.config["CCK"] = cfg

    changes = ChangeCounter()
    statuses = SessionStatus()
    approvals = ApprovalRegistry(cfg.max_pending_approvals, on_change=changes.bump)
    # Regenerated on every boot, so a bookmarked or prefetched action link from
    # a previous run cannot resolve anything.
    nonce = secrets.token_urlsafe(8)

    app.extensions["cck"] = {
        "changes": changes,
        "statuses": statuses,
        "approvals": approvals,
        "nonce": nonce,
    }

    watcher = TranscriptWatcher(cfg.claude_projects_dir, changes)
    watcher.start()
    app.extensions["cck"]["watcher"] = watcher

    # ---------------------------------------------------------------- auth --

    def _is_hook_request() -> bool:
        return request.path.startswith("/hook/")

    @app.before_request
    def _authenticate():
        path = request.path
        if path == "/health" or path.startswith("/static/"):
            return None

        if _is_hook_request():
            # Claude Code runs on this machine; a hook arriving from the LAN is
            # someone else's, so refuse it regardless of the token.
            if request.remote_addr not in LOOPBACK:
                abort(403)
            if not secrets.compare_digest(
                request.headers.get("X-CCK-Token", ""), cfg.token
            ):
                abort(403)
            return None

        supplied = request.args.get("k")
        if supplied and secrets.compare_digest(supplied, cfg.token):
            # Drop the secret from the address bar, keep any other args, and
            # let the bookmark keep working through the cookie.
            rest = {k: v for k, v in request.args.items(multi=False) if k != "k"}
            target = path + (f"?{urlencode(rest)}" if rest else "")
            response = make_response(redirect(target))
            response.set_cookie(
                COOKIE, cfg.token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="Lax"
            )
            return response

        if secrets.compare_digest(request.cookies.get(COOKIE, ""), cfg.token):
            return None

        return Response(
            "<!DOCTYPE html><html><head><meta name=viewport content='width=758'>"
            "<title>cck</title></head><body style='font:21px sans-serif;padding:20px'>"
            "<h1>Not authorised</h1><p>Open the bookmarked link that includes the "
            "access key.</p></body></html>",
            status=403,
            content_type="text/html; charset=utf-8",
        )

    @app.after_request
    def _no_cache(response: Response) -> Response:
        # The Kindle browser caches hard enough to show an approval that was
        # already answered, which is exactly the wrong thing to get stale.
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    def _check_nonce() -> bool:
        return secrets.compare_digest(request.values.get("n", ""), nonce)

    def _base_context() -> dict:
        return {
            "cfg": cfg,
            "change_seq": changes.seq,
            "nonce": nonce,
            "version": __version__,
        }

    def _message(heading: str, detail: str, status: int = 200):
        return (
            render_template("message.html", heading=heading, detail=detail, **_base_context()),
            status,
        )

    # ----------------------------------------------------------- kindle UI --

    @app.get("/")
    def dashboard():
        panes = tmuxctl.list_panes(cfg.tmux_prefix)
        sessions = []
        for session in discover_sessions(cfg.claude_projects_dir):
            pane = tmuxctl.find_pane_for_cwd(panes, session.cwd)
            sessions.append(
                {
                    "session_id": session.session_id,
                    "project": session.project,
                    "git_branch": session.git_branch,
                    "title": session.title,
                    "entry_count": session.entry_count,
                    "live": session.is_live(cfg.live_window_seconds),
                    "status": statuses.get(session.session_id),
                    "ago": _ago(time.time() - session.mtime),
                    "pane": pane.pane_id if pane else "",
                }
            )
        return render_template(
            "dashboard.html",
            pendings=approvals.list(),
            sessions=sessions,
            now=datetime.now().strftime("%H:%M"),
            **_base_context(),
        )

    @app.get("/s/<session_id>")
    def session_view(session_id: str):
        session = find_session(cfg.claude_projects_dir, session_id)
        if session is None:
            return _message("Session not found", session_id, 404)

        expand = request.args.get("x", "")
        try:
            page = int(request.args.get("p", "0"))
        except ValueError:
            page = 0

        entries = read_entries(session.path)
        shown, page, total_pages = paginate(entries, page, cfg.page_size)

        view = []
        for entry in shown:
            expanded = entry.uuid == expand
            item = {
                "kind": entry.kind,
                "uuid": entry.uuid,
                "title": entry.title,
                "body": entry.body,
                "is_error": entry.is_error,
                "expanded": expanded,
                "html": "",
                "shown": entry.body,
                "truncated": False,
            }
            if entry.kind in ("user", "assistant"):
                item["html"] = render_markdown(entry.body)
            else:
                limit = TOOL_USE_CHARS if entry.kind == "tool_use" else TOOL_RESULT_CHARS
                if not expanded and len(entry.body) > limit:
                    item["shown"] = entry.body[:limit] + " ..."
                    item["truncated"] = True
            view.append(item)

        panes = tmuxctl.list_panes(cfg.tmux_prefix)
        pane = tmuxctl.find_pane_for_cwd(panes, session.cwd)
        return render_template(
            "session.html",
            session=session,
            entries=view,
            page=page,
            total_pages=total_pages,
            pane=pane.pane_id if pane else "",
            keys=tmuxctl.ALLOWED_KEYS,
            sent=request.args.get("sent"),
            error=request.args.get("error"),
            **_base_context(),
        )

    # ------------------------------------------------------------ approval --

    @app.get("/approve/<tool_use_id>")
    def approve(tool_use_id: str):
        if not _check_nonce():
            return _message("Stale link", "Reload the dashboard and try again.", 400)
        decision = request.args.get("d", "")
        if decision not in (ALLOW, DENY):
            return _message("Bad request", "Unknown decision.", 400)
        if approvals.resolve(tool_use_id, decision, f"{decision} from Kindle"):
            return redirect("/")
        # Already answered, or it timed out while the page was open. Not an
        # error worth a scary page -- the dashboard shows the truth.
        return redirect("/")

    @app.get("/approve/<tool_use_id>/reason")
    def approve_reason_form(tool_use_id: str):
        pending = approvals.get(tool_use_id)
        if pending is None:
            return redirect("/")
        return render_template("reason.html", p=pending, **_base_context())

    @app.post("/approve/<tool_use_id>/reason")
    def approve_reason(tool_use_id: str):
        if not _check_nonce():
            return _message("Stale form", "Reload the dashboard and try again.", 400)
        reason = (request.form.get("reason") or "").strip()[:2000]
        approvals.resolve(tool_use_id, DENY, reason or "rejected from Kindle")
        return redirect("/")

    # --------------------------------------------------------------- input --

    def _session_error(session_id: str, exc: object) -> str:
        """Send the reason back as a query arg, URL-encoded exactly once."""
        return f"/s/{session_id}?" + urlencode({"error": str(exc)})

    def _pane_for(session_id: str):
        session = find_session(cfg.claude_projects_dir, session_id)
        if session is None:
            return None, None
        panes = tmuxctl.list_panes(cfg.tmux_prefix)
        return session, tmuxctl.find_pane_for_cwd(panes, session.cwd)

    @app.post("/s/<session_id>/send")
    def send(session_id: str):
        if not _check_nonce():
            return _message("Stale form", "Reload the session and try again.", 400)
        session, pane = _pane_for(session_id)
        if session is None:
            return _message("Session not found", session_id, 404)
        if pane is None:
            return redirect(_session_error(session_id, "no tmux pane matched this session"))
        try:
            text = tmuxctl.sanitize_text(request.form.get("text", ""), cfg.max_reply_chars)
            tmuxctl.send_text(pane.pane_id, text)
        except (ValueError, tmuxctl.TmuxError) as exc:
            return redirect(_session_error(session_id, exc))
        changes.bump()
        # Redirect after POST so a Kindle back-navigation cannot resend.
        return redirect(f"/s/{session_id}?sent=1")

    @app.get("/s/<session_id>/key/<key>")
    def send_key(session_id: str, key: str):
        if not _check_nonce():
            return _message("Stale link", "Reload the session and try again.", 400)
        session, pane = _pane_for(session_id)
        if session is None or pane is None:
            return redirect(_session_error(session_id, "no tmux pane matched this session"))
        try:
            tmuxctl.send_key(pane.pane_id, key)
        except tmuxctl.TmuxError as exc:
            return redirect(_session_error(session_id, exc))
        changes.bump()
        return redirect(f"/s/{session_id}?sent=1")

    # ---------------------------------------------------------------- poll --

    @app.get("/api/changed")
    def api_changed():
        try:
            since = int(request.args.get("since", "0"))
        except ValueError:
            since = 0
        return jsonify(seq=changes.wait_for(since, cfg.poll_hold_seconds))

    # --------------------------------------------------------------- hooks --

    @app.post("/hook/permission")
    def hook_permission():
        payload = request.get_json(silent=True) or {}
        tool_use_id = str(payload.get("tool_use_id") or "")
        if not tool_use_id:
            return jsonify({}), 200

        pending = Pending(
            tool_use_id=tool_use_id,
            session_id=str(payload.get("session_id") or ""),
            tool_name=str(payload.get("tool_name") or "tool"),
            tool_input=payload.get("tool_input"),
            cwd=str(payload.get("cwd") or ""),
        )
        if not approvals.register(pending):
            # At capacity. Answering nothing is the safe move: Claude Code
            # falls back to asking in the terminal.
            return jsonify({}), 200

        statuses.set(pending.session_id, "waiting on you")
        try:
            decision = approvals.wait(pending, cfg.approval_hold_seconds)
        finally:
            approvals.discard(tool_use_id)

        if decision is None:
            # Nobody answered in time. An empty body means "no decision", so
            # the normal permission prompt appears in the terminal. This must
            # never fall through to allow.
            statuses.set(pending.session_id, "timed out, ask in terminal")
            return "", 204
        statuses.set(pending.session_id, "working")
        return jsonify(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PermissionRequest",
                    # The documented PermissionRequest fields are decision and
                    # reason; the generic hook output schema spells the same
                    # thing permissionDecision/permissionDecisionReason. Both
                    # are sent so the answer lands whichever the installed
                    # Claude Code version reads, and the unused pair is ignored.
                    "decision": decision,
                    "reason": pending.reason,
                    "permissionDecision": decision,
                    "permissionDecisionReason": pending.reason,
                }
            }
        )

    @app.post("/hook/notify")
    def hook_notify():
        payload = request.get_json(silent=True) or {}
        session_id = str(payload.get("session_id") or "")
        raw = str(
            payload.get("notification_type")
            or payload.get("matcher")
            or payload.get("message")
            or ""
        )
        status = next(
            (label for key, label in NOTIFY_STATUS.items() if key in raw), "needs you"
        )
        statuses.set(session_id, status)
        changes.bump()
        return jsonify({}), 200

    @app.post("/hook/stop")
    def hook_stop():
        payload = request.get_json(silent=True) or {}
        statuses.set(str(payload.get("session_id") or ""), "idle")
        changes.bump()
        return jsonify({}), 200

    @app.get("/health")
    def health():
        return jsonify(ok=True, version=__version__, seq=changes.seq)

    return app
