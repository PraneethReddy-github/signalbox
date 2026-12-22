#!/usr/bin/env python3
"""Tell Claude Code and Codex to report their state to the LED service.

  agent_hooks.py install   add the hooks, leaving your other hooks alone
  agent_hooks.py remove    take them out again
"""

import json
from pathlib import Path
import shutil
import sys


URL = "http://127.0.0.1:7853/agent/"
FILES = {"claude": Path.home() / ".claude" / "settings.json", "codex": Path.home() / ".codex" / "hooks.json"}
AGENTS = {  # event, matcher, state
    "claude": (
        ("UserPromptSubmit", None, "working"),
        ("PostToolBatch", None, "working"),
        ("PreToolUse", "AskUserQuestion|ExitPlanMode", "waiting"),
        ("Notification", "permission_prompt|elicitation_dialog", "waiting"),
        ("StopFailure", None, "failed"),
        ("Stop", None, "done"),
        ("SessionEnd", None, "clear"),
    ),
    "codex": (
        ("UserPromptSubmit", None, "working"),
        ("PostToolUse", None, "working"),
        ("PermissionRequest", None, "waiting"),
        ("Stop", None, "done"),
        ("Interrupt", None, "clear"),
        ("SessionEnd", None, "clear"),
    ),
}


def wire(config, agent, events):
    """The config with exactly these LED hooks for the agent. No events removes them."""
    hooks = {event: [group for group in groups if URL not in json.dumps(group)]
             for event, groups in config.get("hooks", {}).items()}
    for event, matcher, state in events:
        command = ("curl -s -o /dev/null --max-time 1 -H 'Content-Type: application/json' "
                   f"--data-binary @- {URL}{agent}/{state} || true")
        group = {"hooks": [{"type": "command", "command": command, "timeout": 3}]}
        hooks.setdefault(event, []).append(({"matcher": matcher} if matcher else {}) | group)
    return config | {"hooks": {event: groups for event, groups in hooks.items() if groups}}


def main():
    if sys.argv[1:] not in (["install"], ["remove"]):
        sys.exit(__doc__.strip())
    for agent, path in FILES.items():
        if not path.parent.is_dir():
            print(f"{agent}: not found, skipped")
            continue
        config = json.loads(path.read_text()) if path.exists() else {}
        changed = wire(config, agent, AGENTS[agent] if sys.argv[1] == "install" else ())
        if changed == config or not changed["hooks"] and not path.exists():
            print(f"{agent}: nothing to change")
            continue
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + ".before-led"))
        path.write_text(json.dumps(changed, indent=2, ensure_ascii=False) + "\n")
        print(f"{agent}: updated {path}")


if __name__ == "__main__":
    main()
