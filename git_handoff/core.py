"""Common frame: snapshot -> compare -> record.

A layer is a module with:
  NAME: str
  collect(config) -> dict[str, dict]   facts only, JSON-serializable, deterministic
  attention(item) -> list[str]         pure function of one stored item
  summary(item) -> str                 one-line description of one stored item

Snapshots never contain interpretation; attention and summaries are derived
when rendering, so older snapshots stay comparable after the rules change.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import hashlib
import json
import os
import socket
import uuid
from pathlib import Path

SCHEMA = 2  # bump when stored fields change meaning; older snapshots are then not diffed


def dir_bytes(path) -> int:
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += st.st_blocks * 512
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
        except OSError:
            continue
    return total


def mib(n: int) -> int:
    """Round to two significant digits so small churn does not show as change."""
    mib = n / (1024 * 1024)
    if mib < 10:
        return round(mib)
    digits = len(str(int(mib))) - 2
    return int(round(mib, -digits))


APP_DIR = "git-handoff"
LEGACY_APP_DIR = "checkup"  # name before the rename; existing data there keeps working


def app_dir(env_var: str, fallback: str, marker: str) -> Path:
    """Use the legacy directory only when it holds our data and the new one does not exist yet."""
    base = Path(os.environ.get(env_var) or os.path.expanduser(fallback))
    current, legacy = base / APP_DIR, base / LEGACY_APP_DIR
    if not current.exists() and (legacy / marker).exists():
        return legacy
    return current


def default_store() -> Path:
    return app_dir("XDG_STATE_HOME", "~/.local/state", "history")


def default_config() -> Path:
    return app_dir("XDG_CONFIG_HOME", "~/.config", "config.json") / "config.json"


def make_snapshot(layer: str, items: dict, now: _dt.datetime | None = None, *,
                  schema: int = SCHEMA, scope: dict | None = None) -> dict:
    now = now or _dt.datetime.now().astimezone()
    return {
        "schema": schema,
        "layer": layer,
        "collected_at": now.isoformat(timespec="seconds"),
        "host": socket.gethostname(),
        "items": items,
        **({"scope": scope} if scope is not None else {}),
    }


def _latest_path(store: Path, layer: str, scope: dict | None, host: str) -> Path:
    if scope is None:
        return store / f"{layer}.json"
    key = json.dumps([host, scope], sort_keys=True).encode("ascii")
    return store / "scopes" / layer / (hashlib.sha256(key).hexdigest() + ".json")


def load_latest(store: Path, layer: str, scope: dict | None = None) -> dict | None:
    path = _latest_path(store, layer, scope, socket.gethostname())
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return json.load(f)


@contextlib.contextmanager
def locked(store: Path):
    """Serialize compare-and-save across concurrent runs sharing one store."""
    store.mkdir(parents=True, exist_ok=True)
    with open(store / ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def json_text(value: dict) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    # Keep human-readable Unicode and escape undecodable filesystem bytes in JSON.
    return text.encode("utf-8", "backslashreplace").decode("utf-8") + "\n"


def _replace_latest(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def save(store: Path, snapshot: dict) -> Path:
    layer = snapshot["layer"]
    stamp = _dt.datetime.fromisoformat(snapshot["collected_at"]).strftime("%Y%m%dT%H%M%S")
    history = store / "history" / layer
    history.mkdir(parents=True, exist_ok=True)
    text = json_text(snapshot)
    # The timestamp keeps names in chronological order; the suffix keeps two runs
    # in the same second from overwriting each other ("x" refuses to overwrite).
    with open(history / f"{stamp}-{uuid.uuid4().hex[:8]}.json", "x", encoding="utf-8") as f:
        f.write(text)
    latest = store / f"{layer}.json"
    if "scope" in snapshot:
        _replace_latest(_latest_path(store, layer, snapshot["scope"], snapshot["host"]), text)
    _replace_latest(latest, text)
    return latest


def _flatten(value, prefix: tuple = ()) -> dict:
    """Keep literal filenames and other dynamic keys as individual path segments."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out.update(_flatten(v, (*prefix, k)))
        return out
    return {prefix: value}


def diff(old_items: dict | None, new_items: dict, *, structured: bool = False) -> dict:
    """With structured fields, each literal path segment is preserved for JSON clients."""
    old_items = old_items or {}
    added = sorted(set(new_items) - set(old_items))
    removed = sorted(set(old_items) - set(new_items))
    changed, status = {}, {}
    for name in sorted(set(old_items) & set(new_items)):
        was_err = old_items[name].get("kind") == "error"
        is_err = new_items[name].get("kind") == "error"
        if was_err != is_err:
            # A failed probe is not a removal: report the transition, not every field.
            status[name] = "failed" if is_err else "recovered"
            continue
        a, b = _flatten(old_items[name]), _flatten(new_items[name])
        rows = []
        for key in sorted(set(a) | set(b)):
            before, after = a.get(key), b.get(key)
            if before != after:
                if structured:
                    rows.append({"field": list(key), "before": before, "after": after})
                else:
                    rows.append((".".join(key), before, after))
        if rows:
            changed[name] = rows
    return {"added": added, "removed": removed, "changed": changed, "status": status}


def _fmt(v) -> str:
    if v is None:
        return "none"
    if isinstance(v, list):
        return "[" + ", ".join(map(str, v)) + "]" if v else "[]"
    return str(v)


def count_label(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def build_report(layer_mod, snapshot: dict, previous: dict | None) -> dict:
    items = snapshot["items"]
    changes = None
    if previous is None:
        baseline = "first"
    elif previous.get("schema") != snapshot["schema"]:
        baseline = "schema_changed"
    else:
        baseline = "compared"
        changes = diff(previous["items"], items, structured=True)
    attention = {name: flags for name, item in items.items() if (flags := layer_mod.attention(item))}
    cross_attention = getattr(layer_mod, "cross_attention", None)
    if cross_attention:
        # Findings across items (such as overlapping worktree changes) come first: they are the most urgent.
        for name, flags in cross_attention(items).items():
            attention[name] = flags + attention.get(name, [])
    return {
        "collected_at": snapshot["collected_at"],
        "baseline": baseline,
        "previous_at": previous["collected_at"] if previous else None,
        "changes": changes,
        "attention": attention,
        "errors": {name: item["error"] for name, item in items.items() if item.get("kind") == "error"},
    }


def render(layer_mod, snapshot: dict, previous: dict | None) -> str:
    items = snapshot["items"]
    report = build_report(layer_mod, snapshot, previous)
    describe_change = getattr(layer_mod, "describe_change", None)
    lines = [f"# {layer_mod.NAME} — {snapshot['collected_at']} ({count_label(len(items), 'item')})"]
    if report["baseline"] == "first":
        lines.append("\n## Changes\n- First snapshot for this scope.")
    elif report["baseline"] == "schema_changed":
        lines.append(f"\n## Changes\n- The snapshot from {previous['collected_at']} uses a different schema. Save this snapshot to start a new baseline.")
    else:
        d = report["changes"]
        lines.append(f"\n## Changes since {previous['collected_at']}")
        if not (d["added"] or d["removed"] or d["changed"] or d["status"]):
            lines.append("- No changes.")
        for name, st in d["status"].items():
            if st == "failed":
                lines.append(f"- Could not read {name} — {items[name].get('error')}")
            else:
                lines.append(f"- {name} is readable again — {layer_mod.summary(items[name])}")
        for name in d["added"]:
            lines.append(f"- Added {name} — {layer_mod.summary(items[name])}")
        for name in d["removed"]:
            lines.append(f"- Removed {name}")
        for name, rows in d["changed"].items():
            lines.append(f"- {name}")
            for row in rows:
                if describe_change and (description := describe_change(row)):
                    lines.append(f"  - {description}")
                    continue
                key = ".".join(k if k.isprintable() else repr(k) for k in row["field"])
                a, b = row["before"], row["after"]
                if a is None:
                    lines.append(f"  - Added {key}: {_fmt(b)}")
                elif b is None:
                    lines.append(f"  - Removed {key} (was {_fmt(a)})")
                else:
                    lines.append(f"  - {key}: {_fmt(a)} → {_fmt(b)}")

    flagged = report["attention"]
    lines.append("\n## Needs attention")
    if not flagged:
        lines.append("- None.")
    for name in sorted(flagged):
        lines.append(f"- {name}: " + " · ".join(flagged[name]))

    lines.append("\n## Summary")
    for name in sorted(items):
        lines.append(f"- {name}: {layer_mod.summary(items[name])}")
    return "\n".join(lines) + "\n"
