# cck — Claude Kindle Control

Review your running Claude Code sessions from a Kindle Paperwhite on the same
Wi-Fi: read the chat history, approve or reject tool calls, and type replies.

```
┌────────────────┐   HTTP :8377    ┌──────────────────────────────────┐
│ Kindle PW2     │ ──────────────▶ │  cckd  (in WSL2 or on macOS)     │
│ (experimental  │ ◀────────────── │                                  │
│  browser)      │  plain HTML     │   transcripts ── read history    │
└────────────────┘                 │   approvals   ── allow / deny    │
┌────────────────┐  hook POST      │   tmux        ── type replies    │
│ claude in tmux │ ⇄ held open     │                                  │
└────────────────┘                 └──────────────────────────────────┘
```

Three independent channels, so a failure in one does not take the others down:

| Goal | Mechanism | Needs |
|---|---|---|
| Read chat history | tails `~/.claude/projects/*/*.jsonl` | nothing — works on sessions started before cck |
| Approve / reject | Claude Code's `PermissionRequest` HTTP hook, held open server-side | `scripts/install-hooks.py` |
| Type a reply | `tmux send-keys` into the pane running `claude` | starting sessions with `bin/cck` |

---

## Quick start (Windows + WSL2)

Inside WSL:

```bash
git clone <this repo> ~/claudekindcontrol && cd ~/claudekindcontrol
pip install -r requirements.txt
sudo apt install tmux

python3 scripts/install-hooks.py     # registers the hooks in ~/.claude/settings.json
./bin/cckd --print-url               # the URL to bookmark on the Kindle
./bin/cckd                           # leave this running
```

In an **elevated PowerShell** on Windows, once:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\win-networking.ps1
```

That turns on WSL mirrored networking and opens the port on both firewall
layers. Run `wsl --shutdown` if it says to, then start `cckd` again.

Then start Claude Code through the wrapper instead of directly:

```bash
cd ~/my-project && ~/claudekindcontrol/bin/cck      # any claude args pass through
```

`bin/cck` is just `tmux new-session -A -s cck-<project> -- claude "$@"`. You get
the normal Claude Code TUI; the only difference is that the pane now has a name
cck can type into.

### macOS

Identical, minus the networking step — bind directly and accept the firewall
prompt. `brew install tmux`, then `cp scripts/com.cck.daemon.plist
~/Library/LaunchAgents/` (edit the paths first) to run it at login.

---

## Kindle setup

1. Open the browser: **⋮ → Experimental Browser**.
2. Go to the URL from `./bin/cckd --print-url`. It carries the access token
   once; cck sets a cookie and strips the token from the address bar.
3. Bookmark the page. The cookie lasts a year, so the bookmark keeps working.
4. **Kiosk mode** — the Kindle sleeps after ~10 minutes and stops updating.
   To keep it live on a dock, type these in the *search bar* (not the browser):
   `;debugOn` → `~ds` → `;debugOff`. Redo it after every reboot.

   Known side effect: with the screensaver off and the browser open
   continuously, the device clock drifts.

The page reloads **only when something actually changes** — it long-polls a
change counter rather than refreshing on a timer, because every refresh is a
full-screen e-ink repaint. With JavaScript off it falls back to a plain
`<meta refresh>`.

---

## How approvals work

Claude Code's `PermissionRequest` hook is configured as an HTTP hook pointing
at cck. When Claude wants to run something, Claude Code POSTs to cck and
**blocks on the response**. cck parks the request, shows a card on the Kindle,
and answers only when you tap. The terminal shows `Waiting for Kindle…`
meanwhile.

The important property is what happens when nobody answers. After 570 seconds
cck returns an empty `204`, which means *no decision* — and Claude Code falls
back to its normal terminal prompt. A dead bridge, a sleeping Kindle, or a
flat battery can never turn into an automatic approval.

This is also why cck uses `PermissionRequest` rather than `PreToolUse`: on
`PreToolUse` a hook timeout lets the tool call proceed, which would have made
silence mean "yes".

"Reject with reason…" sends your text back as the rejection reason, so Claude
sees *why* and can try a different approach.

---

## Security

**This is unencrypted HTTP.** The Kindle's certificate store cannot be made to
trust a local certificate, so TLS is not an option — the browser rejects
self-signed certs and fails on many modern chains.

What that means concretely: anyone on your Wi-Fi who reaches port 8377 **and
has the token** can approve tool calls in your sessions. Do not run this on a
network you do not trust.

What cck does do:

- A shared secret (`~/.config/cck/config.toml`, mode 0600) gates every page.
- Hook endpoints additionally require a loopback source address and the token
  in a header, so a LAN client cannot forge a permission request.
- Action links carry a nonce regenerated at every boot, so a stale bookmark or
  a prefetch cannot resolve an approval.
- Text bound for a terminal is rejected if it contains escape sequences or
  control characters, and newlines are folded to spaces (Enter submits in the
  TUI, so a multi-line paste would fire a half-written prompt).

To rotate the token: delete `~/.config/cck/config.toml`, restart `cckd`, and
re-bookmark. Re-run `scripts/install-hooks.py` if the port changed.

---

## Configuration

`~/.config/cck/config.toml`, created on first run:

| Key | Default | Notes |
|---|---|---|
| `port` / `bind` | `8377` / `0.0.0.0` | must bind `0.0.0.0`, not localhost, to be LAN-reachable |
| `token` | generated | the shared secret |
| `tmux_prefix` | `cck-` | only panes with this prefix are writable |
| `approval_hold_seconds` | `570` | must stay under the hook's 600s timeout |
| `page_size` | `12` | entries per page turn |
| `max_reply_chars` | `4000` | cap on a typed reply |
| `poll_hold_seconds` | `25` | how long a long-poll waits before answering |
| `safety_refresh_seconds` | `300` | backstop refresh if the poll wedges |

---

## Troubleshooting

**Kindle cannot reach the server.** Check `curl http://<host-ip>:8377/health`
from another machine first. If that fails on Windows, mirrored networking is
probably not active — `wsl --shutdown` and check `%USERPROFILE%\.wslconfig`.
On Windows 10 use `scripts\win-portproxy.ps1 -Install` instead; the WSL IP
changes on every boot, which is what that task refreshes.

**Approvals never appear.** Confirm the hooks are installed with `/hooks` in
Claude Code, and that `CCK_TOKEN` is exported in the shell running `claude`
(`bin/cck` does this). Check `cckd`'s log for `403` — that means a token
mismatch, usually a rotated token with stale hook config.

**Replies do nothing.** The session page says `no tmux pane matched` when the
transcript's `cwd` does not match any `cck-` pane. Start the session with
`bin/cck` from the project directory. `tmux list-panes -a -F
'#{session_name} #{pane_id} #{pane_current_path}'` shows what cck sees.

**Page never updates.** Confirm `/api/changed` responds. If JavaScript is off
in the browser settings, the `<meta refresh>` fallback still applies but is
slower by design.

---

## Development

```bash
python3 -m pytest tests/ -q
```

The suite covers transcript parsing (including a truncated final line, which
happens whenever you read a session that is actively being written), the
blocking approval flow against a real threaded server, the timeout path that
must not allow, nonce and token enforcement, and terminal-input sanitization.

Layout:

```
cck/transcripts.py   read and fold the JSONL into displayable entries
cck/approvals.py     pending registry; blocks a hook request until answered
cck/tmuxctl.py       pane discovery, sanitization, send-keys
cck/state.py         change counter (long-poll) and session status
cck/server.py        Flask routes, token gate, hook endpoints
cck/static/kindle.css   the e-ink constraints, documented inline
```
