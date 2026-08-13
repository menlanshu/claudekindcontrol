#!/usr/bin/env python3
"""Register cck's HTTP hooks in ~/.claude/settings.json.

Merges rather than overwrites, backs up first, and is safe to re-run: any
previously installed cck entries are replaced, not duplicated.

  python3 scripts/install-hooks.py            # install / update
  python3 scripts/install-hooks.py --remove   # take them back out
  python3 scripts/install-hooks.py --dry-run  # show the merged result only
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cck import config  # noqa: E402


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def build_hooks(base: str) -> dict:
    return {
        "PermissionRequest": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "http",
                        "url": f"{base}/hook/permission",
                        "headers": {"X-CCK-Token": "$CCK_TOKEN"},
                        "allowedEnvVars": ["CCK_TOKEN"],
                        # The request is held open until someone answers on the
                        # Kindle. The server returns before this expires; if it
                        # does expire, the terminal prompt takes over.
                        "timeout": 600,
                        "statusMessage": "Waiting for Kindle...",
                    }
                ],
            }
        ],
        "Notification": [
            {
                "matcher": "permission_prompt|idle_prompt|agent_needs_input|agent_completed",
                "hooks": [
                    {
                        "type": "http",
                        "url": f"{base}/hook/notify",
                        "headers": {"X-CCK-Token": "$CCK_TOKEN"},
                        "allowedEnvVars": ["CCK_TOKEN"],
                        "timeout": 10,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "http",
                        "url": f"{base}/hook/stop",
                        "headers": {"X-CCK-Token": "$CCK_TOKEN"},
                        "allowedEnvVars": ["CCK_TOKEN"],
                        "timeout": 10,
                    }
                ],
            }
        ],
    }


def is_ours(group: dict, base: str) -> bool:
    """A matcher group belongs to cck if every handler in it points at us."""
    handlers = group.get("hooks") or []
    if not handlers:
        return False
    return all(str(h.get("url", "")).startswith(base) for h in handlers)


def merge(settings: dict, base: str, remove: bool) -> dict:
    hooks = settings.setdefault("hooks", {})
    ours = build_hooks(base)
    for event in set(hooks) | set(ours):
        existing = [g for g in hooks.get(event, []) if not is_ours(g, base)]
        if not remove:
            existing.extend(ours.get(event, []))
        if existing:
            hooks[event] = existing
        else:
            hooks.pop(event, None)
    if not hooks:
        settings.pop("hooks", None)
    return settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    cfg = config.load()
    base = f"http://{args.host}:{cfg.port}"

    path = settings_path()
    settings = {}
    if path.exists():
        try:
            settings = json.loads(path.read_text() or "{}")
        except ValueError:
            print(f"{path} is not valid JSON; refusing to touch it", file=sys.stderr)
            return 1
        if not isinstance(settings, dict):
            print(f"{path} is not a JSON object; refusing to touch it", file=sys.stderr)
            return 1

    merged = merge(settings, base, args.remove)
    rendered = json.dumps(merged, indent=2) + "\n"

    if args.dry_run:
        print(rendered)
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_suffix(f".json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
        print(f"backed up {path} -> {backup}")
    path.write_text(rendered)

    print(f"{'removed' if args.remove else 'installed'} cck hooks in {path}")
    if not args.remove:
        print(f"hook endpoint: {base}")
        print("CCK_TOKEN must be exported in the shell that runs claude;")
        print("bin/cck does that for you.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
