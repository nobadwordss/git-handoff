"""git-handoff: read-only state snapshots with diffs against the previous run."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

from . import core, machine, projects, setup

LAYERS = {projects.NAME: projects, machine.NAME: machine}


def load_config(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def enclosing_checkout(start: Path) -> Path | None:
    """The nearest directory at or above start that is a Git checkout, like `git status` uses."""
    for directory in (start, *start.parents):
        if (directory / ".git").exists():
            return directory
    return None


def _common_options(p: argparse.ArgumentParser):
    p.add_argument("--store", metavar="DIR", type=Path, default=core.default_store(), help="directory for snapshots and history")
    p.add_argument("--config", metavar="FILE", type=Path, default=core.default_config(),
                   help="read settings from this JSON file")


def inspect(layers: list[str], config: dict, store: Path, *, save: bool, json_mode: str | None,
            saved_message: bool = True) -> int:
    payload, status = {}, 0
    for i, name in enumerate(layers):
        mod = LAYERS[name]
        sep = "\n" if i else ""
        try:
            settings = config.get(name, {})
            if mod is projects:
                scope, items = projects.collect_scoped(settings)
            else:
                scope, items = None, mod.collect(settings)
        except Exception as e:  # never record a failed layer as an empty one
            status = 1
            error = f"{type(e).__name__}: {e}"
            sys.stderr.write(f"{sep}# {name} — collection failed: {error}\nSkipping this snapshot.\n")
            if json_mode == "report":
                payload[name] = {"baseline": "unavailable", "changes": None, "attention": {}, "errors": {name: error}}
            continue
        snapshot = core.make_snapshot(name, items, scope=scope, schema=getattr(mod, "SCHEMA", core.SCHEMA))
        with core.locked(store) if save else contextlib.nullcontext():
            previous = None
            if json_mode == "full":
                payload[name] = snapshot
            else:
                previous = core.load_latest(store, name, scope)
                if json_mode == "report":
                    report = core.build_report(mod, snapshot, previous)
                    if mod is projects:
                        report["scope"] = scope
                        report["worktrees"] = projects.report_worktrees(items, selected="project" in scope)
                        report["overlaps"] = projects.find_overlaps(items)
                    payload[name] = report
                else:
                    sys.stdout.write(sep + core.render(mod, snapshot, previous))
            if save:
                path = core.save(store, snapshot)
                if json_mode is None and saved_message:
                    sys.stdout.write(f"\nSaved snapshot to {path}\n")
            elif json_mode is None and previous is None:
                sys.stdout.write("\nNothing was saved. Run with --save to record this as the baseline.\n")
    if json_mode:
        sys.stdout.write(core.json_text(payload))
    return status


def start(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="git handoff start",
        description="For coding agents at session start: show what changed in this checkout and its worktrees "
                    "since the last session, then save a new baseline. Prints nothing outside a Git checkout.")
    p.add_argument("--report-json", action="store_true", help="print the report as JSON")
    _common_options(p)
    args = p.parse_args(argv)
    # Claude Code sets CLAUDE_PROJECT_DIR for hooks; other agents run this from the repository.
    checkout = enclosing_checkout(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve())
    if checkout is None:
        return 0
    config = load_config(args.config)
    config[projects.NAME] = {"project": str(checkout)}
    return inspect([projects.NAME], config, args.store, save=True,
                   json_mode="report" if args.report_json else None, saved_message=False)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["start"]:
        return start(argv[1:])
    if argv[:1] == ["setup"]:
        return setup.main(argv[1:])

    p = argparse.ArgumentParser(
        prog="git handoff",
        description="Show what changed across Git worktrees and the local system since the last saved snapshot. "
                    "Nothing is saved unless you pass --save.",
        epilog="commands:\n"
               "  git handoff start         for agents at session start: report, then save a new baseline\n"
               "  git handoff setup claude  run `start` automatically in Claude Code sessions\n"
               "  git handoff setup codex   tell Codex to run `start` at session start",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("layers", nargs="*", metavar="LAYER",
                   help=f"layers to inspect: {', '.join(LAYERS)} (default: the current checkout inside a Git repository, otherwise all; machine only on Linux)")
    saving = p.add_mutually_exclusive_group()
    saving.add_argument("--save", action="store_true", help="save this snapshot as the new baseline")
    saving.add_argument("--no-save", action="store_true", help="compare without saving (the default)")
    output = p.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="print the full snapshot for each layer as JSON")
    output.add_argument("--report-json", action="store_true", help="print changes, items that need attention, and errors as JSON")
    _common_options(p)
    selection = p.add_mutually_exclusive_group()
    selection.add_argument("--root", metavar="DIR", action="append", dest="roots", help="inspect projects under DIR (repeat for multiple roots)")
    selection.add_argument("--project", metavar="PATH", help="inspect the Git checkout at PATH and its linked worktrees")
    args = p.parse_args(argv)
    if not args.layers and not args.roots and args.project is None:
        # With no selection, behave like other git subcommands: inspect the checkout we are in.
        checkout = enclosing_checkout(Path.cwd())
        if checkout is not None:
            args.project = str(checkout)
    unknown = [n for n in args.layers if n not in LAYERS]
    if unknown:
        p.error(f"unrecognized layer: {', '.join(unknown)} (choose from {', '.join(LAYERS)})")
    # The machine layer targets Fedora; elsewhere it runs only when asked for by name.
    default_layers = [n for n in LAYERS if n != machine.NAME or sys.platform.startswith("linux")]
    layers = args.layers or ([projects.NAME] if args.project is not None else default_layers)
    if args.project is not None and projects.NAME not in layers:
        p.error("--project requires the projects layer")

    config = load_config(args.config)
    if args.roots:
        config[projects.NAME] = {"roots": args.roots}
    elif args.project is not None:
        config[projects.NAME] = {"project": args.project}
    json_mode = "full" if args.json else "report" if args.report_json else None
    return inspect(layers, config, args.store, save=args.save, json_mode=json_mode)


if __name__ == "__main__":
    sys.exit(main())
