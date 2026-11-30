"""git-handoff: read-only state snapshots with diffs against the previous run."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

from . import core, machine, projects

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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="git handoff", description="Show what changed across Git worktrees and the local system since the last snapshot.")
    p.add_argument("layers", nargs="*", metavar="LAYER",
                   help=f"layers to inspect: {', '.join(LAYERS)} (default: the current checkout inside a Git repository, otherwise all; machine only on Linux)")
    p.add_argument("--no-save", action="store_true", help="compare with the last snapshot without saving a new one")
    output = p.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="print the full snapshot for each layer as JSON")
    output.add_argument("--report-json", action="store_true", help="print changes, items that need attention, and errors as JSON")
    p.add_argument("--store", metavar="DIR", type=Path, default=core.default_store(), help="directory for snapshots and history")
    p.add_argument("--config", metavar="FILE", type=Path, default=core.default_config(),
                   help="read settings from this JSON file")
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

    payload, status = {}, 0
    json_output = args.json or args.report_json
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
            if args.report_json:
                payload[name] = {"baseline": "unavailable", "changes": None, "attention": {}, "errors": {name: error}}
            continue
        snapshot = core.make_snapshot(name, items, scope=scope, schema=getattr(mod, "SCHEMA", core.SCHEMA))
        with contextlib.nullcontext() if args.no_save else core.locked(args.store):
            if args.json:
                payload[name] = snapshot
            else:
                previous = core.load_latest(args.store, name, scope)
                if args.report_json:
                    report = core.build_report(mod, snapshot, previous)
                    if mod is projects:
                        report["scope"] = scope
                        report["worktrees"] = projects.report_worktrees(items, selected="project" in scope)
                        report["overlaps"] = projects.find_overlaps(items)
                    payload[name] = report
                else:
                    sys.stdout.write(sep + core.render(mod, snapshot, previous))
            if not args.no_save:
                path = core.save(args.store, snapshot)
                if not json_output:
                    sys.stdout.write(f"\nSaved snapshot to {path}\n")
    if json_output:
        sys.stdout.write(core.json_text(payload))
    return status


if __name__ == "__main__":
    sys.exit(main())
