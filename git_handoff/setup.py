"""`git handoff setup`: make coding agents run `git handoff start` when a session begins.

These are the only commands that write outside the snapshot store, and only to the agent
settings file they name. Running one again changes nothing; --remove undoes it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HOOK_COMMAND = "git handoff start"
HOOK_MATCHER = "startup|resume"
BLOCK_START = "<!-- git-handoff:start -->"
BLOCK_END = "<!-- git-handoff:end -->"
AGENTS_BLOCK = f"""{BLOCK_START}
## Session start (git-handoff)

At the start of each session, run `{HOOK_COMMAND}` and read its output before making changes.
It shows what changed in this repository's worktrees since the last session, and which files
another worktree is also changing. It prints nothing outside a Git repository.
{BLOCK_END}
"""


def _display(path: Path) -> str:
    home = Path.home()
    try:
        return "~/" + str(path.relative_to(home))
    except ValueError:
        return str(path)


def _write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _checkout() -> Path | None:
    from .__main__ import enclosing_checkout
    return enclosing_checkout(Path.cwd().resolve())


def _is_ours(entry) -> bool:
    return isinstance(entry, dict) and any(
        isinstance(h, dict) and "handoff start" in str(h.get("command", "")) for h in entry.get("hooks", []))


def setup_claude(path: Path, remove: bool) -> int:
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        settings = json.loads(text) if text.strip() else {}
    except (OSError, json.JSONDecodeError) as e:
        sys.stderr.write(f"Could not read {_display(path)}: {e}\nNothing was changed.\n")
        return 1
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    session_start = hooks.get("SessionStart", []) if isinstance(hooks, dict) else None
    if not isinstance(session_start, list):
        sys.stderr.write(f"{_display(path)} has an unexpected format. Nothing was changed.\n")
        return 1
    present = any(_is_ours(entry) for entry in session_start)
    if remove:
        if not present:
            print(f"No git-handoff hook in {_display(path)}. Nothing to remove.")
            return 0
        hooks["SessionStart"] = [entry for entry in session_start if not _is_ours(entry)]
        if not hooks["SessionStart"]:
            del hooks["SessionStart"]
        if not hooks:
            del settings["hooks"]
        _write(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
        print(f"Removed the git-handoff hook from {_display(path)}.")
        return 0
    if present:
        print(f"Claude Code is already set up in {_display(path)}. Nothing changed.")
        return 0
    session_start.append({"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "command": HOOK_COMMAND}]})
    hooks["SessionStart"] = session_start
    settings["hooks"] = hooks
    _write(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    print(f"Added a SessionStart hook to {_display(path)}.")
    print(f"New and resumed Claude Code sessions will run `{HOOK_COMMAND}` and see its report.")
    return 0


def setup_codex(path: Path, remove: bool) -> int:
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError as e:
        sys.stderr.write(f"Could not read {_display(path)}: {e}\nNothing was changed.\n")
        return 1
    start, end = text.find(BLOCK_START), text.find(BLOCK_END)
    present = start != -1 and end > start
    if remove:
        if not present:
            print(f"No git-handoff section in {_display(path)}. Nothing to remove.")
            return 0
        parts = [part for part in (text[:start].rstrip("\n"), text[end + len(BLOCK_END):].strip("\n")) if part]
        _write(path, "\n\n".join(parts) + "\n" if parts else "")
        print(f"Removed the git-handoff section from {_display(path)}.")
        return 0
    if present:
        print(f"Codex is already set up in {_display(path)}. Nothing changed.")
        return 0
    _write(path, (text.rstrip("\n") + "\n\n" if text.strip() else "") + AGENTS_BLOCK)
    print(f"Added a session-start section to {_display(path)}.")
    print(f"Codex reads it and will run `{HOOK_COMMAND}` at the start of each session.")
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="git handoff setup",
        description="Make a coding agent run `git handoff start` at the beginning of every session.")
    p.add_argument("agent", choices=["claude", "codex"], help="claude: Claude Code hook; codex: AGENTS.md instructions")
    p.add_argument("--repo", action="store_true",
                   help="set up only the current repository (writes a file to commit) instead of every project")
    p.add_argument("--remove", action="store_true", help="undo the setup")
    args = p.parse_args(argv)

    if args.repo:
        checkout = _checkout()
        if checkout is None:
            p.error("--repo must be run inside a Git checkout")
        path = checkout / (".claude/settings.json" if args.agent == "claude" else "AGENTS.md")
    elif args.agent == "claude":
        path = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
    else:
        path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "AGENTS.md"

    status = (setup_claude if args.agent == "claude" else setup_codex)(path, args.remove)
    override = path.with_name("AGENTS.override.md")
    if status == 0 and args.agent == "codex" and not args.remove and override.exists() and override.read_text(encoding="utf-8").strip():
        print(f"Note: Codex reads {_display(override)} instead of {path.name} while it has content. "
              "Remove it or copy the section there.")
    if status == 0 and not args.remove:
        if args.repo:
            print(f"Commit {path.relative_to(checkout)} so every worktree of this repository picks it up.")
        if not shutil.which("git-handoff"):
            print("Note: `git-handoff` is not on your PATH yet, so the agent cannot run it. Install it first.")
    return status
