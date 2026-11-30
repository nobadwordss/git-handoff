"""Projects layer: state of every directory under the configured roots.

Read-only: git runs with GIT_OPTIONAL_LOCKS=0 so `status` does not refresh the
index, with lazy fetching and fsmonitor hooks disabled, and with no inherited
GIT_* variables that could point it at another repository. Repositories using a
split index are skipped, because git refreshes the shared index's mtime when
reading it. Nothing is fetched; ahead/behind counts reflect the last fetch.
Remote URLs are not stored (they can embed credentials), only remote names.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from .core import count_label, dir_bytes as _dir_bytes, mib as _mib

NAME = "projects"
SCHEMA = 4  # 4: branch_paths (committed changes since the main checkout's HEAD)

ARTIFACT_DIRS = ("target", "node_modules", ".venv", "venv", "dist", "build", ".gradle")
ARTIFACT_DEPTH = 2
PATHS_SHOWN = 10
OVERLAPS_SHOWN = 5
LARGE_ARTIFACT_MIB = 1024


def _git_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return env


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.fsmonitor=false", *args],
        capture_output=True, env=_git_env(), timeout=60, check=True,
    )
    # NUL-delimited paths may contain literal CR/LF and non-UTF-8 bytes.
    return os.fsdecode(result.stdout)


class RootMissing(RuntimeError):
    """A configured root is unavailable; the layer must not be saved as empty."""


def _artifacts(root: Path) -> dict:
    found = {}

    def walk(path: Path, depth: int):
        try:
            entries = sorted(os.scandir(path), key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False) or entry.name == ".git":
                continue
            rel = os.path.relpath(entry.path, root)
            if entry.name in ARTIFACT_DIRS:
                size = _mib(_dir_bytes(Path(entry.path)))
                if size:
                    found[rel] = size
            elif depth < ARTIFACT_DEPTH:
                walk(Path(entry.path), depth + 1)

    walk(root, 1)
    return found


def _parse_status(raw: str) -> dict:
    """Parse `git status --porcelain=v2 --branch -z` output."""
    info = {"branch": None, "head": None, "upstream": None, "ahead": 0, "behind": 0,
            "staged": 0, "modified": 0, "deleted": 0, "conflicted": 0, "untracked": [],
            "tracked_paths": {}}
    records = raw.split("\0")
    i = 0
    while i < len(records):
        line = records[i]
        i += 1
        if line.startswith("# branch.oid "):
            oid = line.split()[2]
            info["head"] = None if oid == "(initial)" else oid[:7]
        elif line.startswith("# branch.head "):
            head = line.split(" ", 2)[2]
            info["branch"] = None if head == "(detached)" else head
        elif line.startswith("# branch.upstream "):
            info["upstream"] = line.split(" ", 2)[2]
        elif line.startswith("# branch.ab "):
            _, _, a, b = line.split()
            info["ahead"], info["behind"] = int(a), -int(b)
        elif line.startswith(("1 ", "2 ")):
            rename = line.startswith("2 ")
            fields = line.split(" ", 9 if rename else 8)
            xy, path = fields[1], fields[-1]
            change = {"xy": xy}
            if xy[0] != ".":
                info["staged"] += 1
            if xy[1] == "D":
                info["deleted"] += 1
            elif xy[1] != ".":
                info["modified"] += 1
            if rename:
                change["from"] = records[i]
                i += 1
            info["tracked_paths"][path] = change
        elif line.startswith("u "):
            fields = line.split(" ", 10)
            info["tracked_paths"][fields[-1]] = {"xy": fields[1]}
            info["conflicted"] += 1
        elif line.startswith("? "):
            info["untracked"].append(line[2:])
    return info


def _branches(repo: Path) -> dict:
    out = _git(repo, "for-each-ref", "--format=%(refname:short)\t%(upstream:short)\t%(upstream:track)", "refs/heads")
    no_upstream, unpushed, gone = [], {}, []
    for line in out.splitlines():
        name, upstream, track = (line.split("\t") + ["", ""])[:3]
        if not upstream:
            no_upstream.append(name)
        elif track == "[gone]":
            gone.append(name)
        elif "ahead" in track:
            n = int(track.split("ahead ")[1].split(",")[0].rstrip("]"))
            unpushed[name] = n
    return {"count": len(out.splitlines()), "no_upstream": sorted(no_upstream),
            "unpushed": dict(sorted(unpushed.items())), "upstream_gone": sorted(gone)}


def _uses_split_index(repo: Path) -> bool:
    git_dir = repo / ".git"
    if git_dir.is_file():  # linked worktree or submodule: resolve the real git dir
        git_dir = Path(_git(repo, "rev-parse", "--absolute-git-dir").removesuffix("\n"))
    return any(git_dir.glob("sharedindex.*"))


def _worktrees(repo: Path) -> tuple[str, list[str]]:
    raw = _git(repo, "worktree", "list", "--porcelain", "-z")
    paths = []
    records = raw.rstrip("\0").split("\0\0")
    for record in records:
        fields = record.split("\0")
        if not fields[0].startswith("worktree "):
            raise ValueError(f"Could not parse the worktree list for {repo}")
        path = str((repo / fields[0].removeprefix("worktree ")).resolve())
        paths.append((path, "bare" in fields))
    # Git lists the main worktree first, even when invoked from a linked checkout.
    group = paths[0][0]
    members = [path for path, bare in paths if not bare]
    # With --separate-git-dir, Git may list the main checkout's metadata directory.
    if str(repo) not in members and not paths[0][1]:
        git_dir = _git(repo, "rev-parse", "--absolute-git-dir").removesuffix("\n")
        if str(Path(git_dir).resolve()) == group:
            members[0] = str(repo)
    return group, members


def _base_commit(group: str) -> str | None:
    """HEAD of the repository's main checkout: the point other worktrees branch from."""
    try:
        return _git(Path(group), "rev-parse", "--verify", "--quiet", "HEAD^{commit}").strip() or None
    except (subprocess.SubprocessError, OSError):
        return None


def _branch_paths(repo: Path, base: str | None) -> dict:
    """Files changed in commits on this checkout since it diverged from base, with their blob IDs."""
    if not base:
        return {}
    try:
        fork = _git(repo, "merge-base", "HEAD", base).strip()
    except subprocess.CalledProcessError:
        return {}  # unrelated histories or no commits yet
    raw = _git(repo, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", fork, "HEAD")
    records = raw.split("\0")
    paths = {}
    for meta, path in zip(records[0::2], records[1::2]):
        if not meta.startswith(":"):
            continue
        blob, status = meta.split()[3], meta.split()[4]
        paths[path] = "deleted" if status == "D" else blob[:12]
    return dict(sorted(paths.items()))


def collect_repo(repo: Path, family: tuple[str, list[str]] | None = None, base: str | None = None) -> dict:
    if _uses_split_index(repo):
        return {"kind": "error", "error": "Skipped because reading a split index updates its modification time"}
    group, worktrees = family if family is not None else _worktrees(repo)
    status = _parse_status(_git(repo, "status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all"))
    untracked_files = len(status.pop("untracked"))
    # The collapsed view (whole new directories as one entry) is easier to read.
    shown = sorted(_parse_status(_git(repo, "status", "--porcelain=v2", "-z", "--untracked-files=normal"))["untracked"])
    last = None
    if status["head"]:
        date, subject = _git(repo, "log", "-1", "--format=%cs%x09%s").rstrip("\n").split("\t", 1)
        last = {"date": date, "subject": subject}
    stashes = len(_git(repo, "stash", "list").splitlines())
    return {
        "kind": "git",
        "branch": status["branch"],
        "head": status["head"],
        "last_commit": last,
        "remotes": sorted(_git(repo, "remote").split()),
        "upstream": status["upstream"],
        "ahead": status["ahead"],
        "behind": status["behind"],
        "changes": {k: status[k] for k in ("staged", "modified", "deleted", "conflicted")} | {"untracked": untracked_files},
        "tracked_paths": status["tracked_paths"],
        "untracked_paths": shown[:PATHS_SHOWN],
        "branch_paths": _branch_paths(repo, base) if status["head"] else {},
        "stashes": stashes,
        "worktree_group": group,
        "extra_worktrees": len(worktrees) - 1,
        "branches": _branches(repo),
        "artifacts_mib": _artifacts(repo),
    }


def collect_plain(path: Path) -> dict:
    newest = 0.0
    for dirpath, dirnames, filenames in os.walk(path):
        for f in filenames:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, f)).st_mtime)
            except OSError:
                pass
    return {
        "kind": "plain",
        "size_mib": _mib(_dir_bytes(path)),
        "newest_file": datetime.fromtimestamp(newest).strftime("%Y-%m-%d") if newest else None,
        "artifacts_mib": _artifacts(path),
    }


def _selection(config: dict) -> dict:
    if "project" in config:
        return {"project": str(Path(config["project"]).expanduser().resolve())}
    roots = config.get("roots")
    if not roots:
        legacy_root = Path.home() / "프로젝트"
        roots = [legacy_root if legacy_root.is_dir() else Path.home() / "Projects"]
    return {"roots": sorted({str(Path(root).expanduser().resolve()) for root in roots})}


def _project_dirs(selection: dict):
    if "project" in selection:
        repo = Path(selection["project"])
        if not (repo / ".git").exists():
            raise RootMissing(f"No Git worktree found at {repo}")
        yield repo
        return
    for root in selection["roots"]:
        base = Path(root)
        if not base.is_dir():
            raise RootMissing(f"Project root not found: {base}")
        for entry in sorted(base.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."):
                yield entry


def collect_scoped(config: dict) -> tuple[dict, dict]:
    selection = _selection(config)
    items = {}
    families = {}
    # Discover once per repository, then read each registered checkout independently.
    for repo in _project_dirs(selection):
        path = str(repo)
        if path in families or path in items:
            continue
        try:
            if not (repo / ".git").exists():
                items[path] = collect_plain(repo)
                continue
            family = _worktrees(repo)
            group, members = family
            if path not in members:
                raise ValueError(f"Git does not list {path} as a worktree")
            if "project" in selection:
                selection["project"] = group
            if group not in members:
                families.pop(group, None)  # a later root may identify the real main checkout
            for member in members:
                families[member] = family
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            if "project" in selection:
                # Without the registry we cannot determine the selected repository's scope.
                raise
            items[path] = {"kind": "error", "error": f"{type(e).__name__}: {e}"[:300]}
    bases = {}
    for path, family in families.items():
        repo = Path(path)
        try:
            if not (repo / ".git").exists():
                raise FileNotFoundError(f"Registered worktree is unavailable: {path}")
            if family[0] not in bases:
                bases[family[0]] = _base_commit(family[0])
            items[path] = collect_repo(repo, family, bases[family[0]])
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            items[path] = {"kind": "error", "error": f"{type(e).__name__}: {e}"[:300]}
    return selection, items


def collect(config: dict) -> dict:
    return collect_scoped(config)[1]


def report_worktrees(items: dict, *, selected: bool) -> dict:
    result = {}
    for path, item in items.items():
        if item["kind"] != "git":
            continue
        tracked = item["tracked_paths"]
        untracked = item["changes"]["untracked"]
        dirty = bool(tracked or untracked)
        if dirty or selected or item["extra_worktrees"]:
            tree = {"branch": item["branch"], "head": item["head"], "dirty": dirty}
            if item["extra_worktrees"]:
                tree["group"] = item["worktree_group"]
            if tracked:
                tree["tracked_paths"] = {p: tracked[p] for p in sorted(tracked)[:PATHS_SHOWN]}
                if len(tracked) > PATHS_SHOWN:
                    tree["tracked_total"] = len(tracked)
            if untracked:
                tree.update(untracked=untracked, untracked_paths=item["untracked_paths"])
            result[path] = tree
    return result


def _touches(item: dict) -> dict:
    """Per relative path: whether it has uncommitted changes and its blob as committed on this branch."""
    touched = {}
    for path, change in item.get("tracked_paths", {}).items():
        for p in (path, change.get("from")):
            if p:
                touched.setdefault(p, {"uncommitted": False, "blob": None})["uncommitted"] = True
    for path, blob in item.get("branch_paths", {}).items():
        touched.setdefault(path, {"uncommitted": False, "blob": None})["blob"] = blob
    return touched


def _conflicts(a: dict, b: dict) -> bool:
    if a["blob"] is not None and a["blob"] == b["blob"]:
        # Both branches carry the same committed version (shared commits). Only fresh edits on both sides clash.
        return a["uncommitted"] and b["uncommitted"]
    return True


def _how(touch: dict) -> str:
    parts = (["committed"] if touch["blob"] is not None else []) + (["uncommitted"] if touch["uncommitted"] else [])
    return " + ".join(parts)


def find_overlaps(items: dict) -> list[dict]:
    """Files changed in more than one worktree of the same repository, in ways that can conflict on merge."""
    groups = {}
    for name, item in items.items():
        if item.get("kind") == "git":
            groups.setdefault(item["worktree_group"], {})[name] = _touches(item)
    overlaps = []
    for group in sorted(groups):
        trees = groups[group]
        for path in sorted({p for touched in trees.values() for p in touched}):
            holders = {name: touched[path] for name, touched in trees.items() if path in touched}
            partners = {}
            names = sorted(holders)
            for i, n in enumerate(names):
                for m in names[i + 1:]:
                    if _conflicts(holders[n], holders[m]):
                        partners.setdefault(n, []).append(m)
                        partners.setdefault(m, []).append(n)
            if partners:
                overlaps.append({"group": group, "path": path, "worktrees": {
                    n: {"changes": _how(holders[n]), "conflicts_with": sorted(partners[n])} for n in sorted(partners)}})
    return overlaps


def cross_attention(items: dict) -> dict:
    """Findings that need more than one item: overlapping changes across worktrees."""
    found = {}
    for overlap in find_overlaps(items):
        trees = overlap["worktrees"]
        for name, tree in trees.items():
            others = [f"{items[o].get('branch') or 'detached HEAD'} ({trees[o]['changes']})" for o in tree["conflicts_with"]]
            found.setdefault(name, []).append(f"{overlap['path']!r} also changed on " + ", ".join(others))
    flags = {}
    for name, entries in found.items():
        shown = "; ".join(entries[:OVERLAPS_SHOWN])
        if len(entries) > OVERLAPS_SHOWN:
            shown += f" ({count_label(len(entries) - OVERLAPS_SHOWN, 'more file')})"
        flags[name] = [f"Overlaps with other worktrees: {shown}"]
    return flags


def describe_change(row: dict) -> str | None:
    field = row["field"]
    if len(field) == 2 and field[0] == "branch_paths":
        path, before, after = field[1], row["before"], row["after"]
        if before is None:
            return f"{path!r} is now changed in commits on this branch"
        if after is None:
            return f"{path!r} no longer differs from the main checkout in this branch's commits"
        return f"{path!r} has a different committed version on this branch"
    if len(field) != 3 or field[0] != "tracked_paths" or field[2] != "xy":
        return None
    path, before, after = field[1], row["before"], row["after"]
    if before is None:
        return f"{path!r} now has uncommitted changes ({after})"
    if after is None:
        return f"Git no longer lists {path!r} as changed (was {before})"
    return f"{path!r} changed status from {before} to {after}"


def _tracked_count(item: dict) -> int:
    if "tracked_paths" in item:
        return len(item["tracked_paths"])
    # Schema 2 snapshots only recorded counts.
    return sum(item["changes"][k] for k in ("staged", "modified", "deleted", "conflicted"))


def attention(item: dict) -> list[str]:
    kind = item.get("kind")
    if kind == "error":
        return [f"Could not read project: {item.get('error')}"]
    flags = []
    if kind == "plain":
        flags.append("No Git repository in this directory")
    if kind == "git":
        c = item["changes"]
        if c["untracked"]:
            flags.append(count_label(c["untracked"], "untracked file"))
        tracked = _tracked_count(item)
        if tracked:
            flags.append(f"{count_label(tracked, 'tracked file')} with uncommitted changes")
        if item["branch"] is None:
            flags.append("Detached HEAD")
        elif item["remotes"] and not item["upstream"]:
            flags.append(f"Branch '{item['branch']}' has no upstream")
        if not item["remotes"]:
            flags.append("No Git remotes configured")
        if item["ahead"]:
            flags.append(f"{count_label(item['ahead'], 'commit')} ahead of {item['upstream']}")
        if item["behind"]:
            flags.append(f"{count_label(item['behind'], 'commit')} behind {item['upstream']} as of the last fetch")
        others = {b: n for b, n in item["branches"]["unpushed"].items() if b != item["branch"]}
        if others:
            flags.append("Other branches ahead of their upstream: " + ", ".join(f"{b} (+{n})" for b, n in others.items()))
        if item["branches"]["upstream_gone"]:
            flags.append("Branches whose upstream is gone: " + ", ".join(item["branches"]["upstream_gone"]))
        if item["stashes"]:
            flags.append(count_label(item["stashes"], "stash entry", "stash entries"))
    total = sum(item.get("artifacts_mib", {}).values())
    if total >= LARGE_ARTIFACT_MIB:
        flags.append(f"Build artifacts use {total / 1024:.1f} GiB")
    return flags


def summary(item: dict) -> str:
    kind = item.get("kind")
    if kind == "error":
        return "Could not read project"
    if kind == "plain":
        newest = f"latest file modified {item['newest_file']}" if item["newest_file"] else "no files found"
        return f"No Git repository · {item['size_mib']} MiB · {newest}"
    last = item["last_commit"]
    last_commit = f"last commit {last['date']}" if last else "no commits yet"
    c = item["changes"]
    tracked = item.get("tracked_paths", {})
    dirty = _tracked_count(item) + c["untracked"]
    state = count_label(dirty, "changed file") if dirty else "clean"
    paths = [f"{tracked[p]['xy']} {p!r}" for p in sorted(tracked)[:PATHS_SHOWN]]
    paths.extend(f"?? {p!r}" for p in item["untracked_paths"])
    if paths:
        state += " · " + ", ".join(paths)
        if len(tracked) > PATHS_SHOWN:
            state += f" ({count_label(len(tracked) - PATHS_SHOWN, 'more tracked file')})"
    return f"{item['branch'] or 'detached HEAD'} @ {item['head'] or '-'} · {last_commit} · {state}"
