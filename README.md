# Checkup

Show your coding agent what changed across Git worktrees since its last session.

Both worktrees were clean at the last snapshot. After an edit in the linked `fix/auth` worktree, checking the main checkout shows where to pick up. This excerpt uses `/tmp/checkup-demo` for the temporary directory in the [worktree example](#try-the-worktree-example).

```console
$ ./checkup.sh --project "$demo/api" --store "$demo/snapshots" --no-save
## Changes since 2026-11-30T09:00:00+00:00
- /tmp/checkup-demo/api-auth
  - changes.modified: 0 → 1
  - 'auth.py' now has uncommitted changes (.M)
...
## Summary
- /tmp/checkup-demo/api: main @ 47598c6 · last commit 2026-11-30 · clean
- /tmp/checkup-demo/api-auth: fix/auth @ 47598c6 · last commit 2026-11-30 · 1 changed file · .M 'auth.py'
```

## Quick start

On Linux, the projects layer uses Git with support for `git worktree list --porcelain -z` and Python 3.10 or later at `/usr/bin/python3`. Run these commands in a terminal. They check the clone itself, so you can try Checkup before pointing it at your own work.

```sh
git clone https://github.com/nobadwordss/checkup.git
cd checkup
./checkup.sh --project . --report-json            # Save a baseline at the start of a session
./checkup.sh --project . --report-json --no-save  # Compare current state with that baseline
```

The first report has `"baseline": "first"` and `"changes": null`. On a second run, the same two modified files still warrant attention even when every field in `changes` is empty.

```json
{
  "baseline": "compared",
  "changes": {"added": [], "removed": [], "changed": {}, "status": {}},
  "attention": {
    "/tmp/checkup-demo/api": ["2 tracked files with uncommitted changes"]
  }
}
```

If you revert the edit to `a.py` and edit `b.py`, Checkup reports both paths even though the file count stays the same. It records Git status. Further edits to a file that still has the same status produce no new entry in the comparison.

### Try the worktree example

From the Checkup clone, run this block in the same shell. It creates a temporary repository, two worktrees, and a separate snapshot store.

```sh
demo=$(mktemp -d)
git init -q -b main "$demo/api"
printf 'SESSION_TIMEOUT = 900\n' > "$demo/api/auth.py"
git -C "$demo/api" add auth.py
git -C "$demo/api" -c user.name=Demo -c user.email=demo@example.invalid \
    -c commit.gpgSign=false commit -qm "Set the session timeout"
git -C "$demo/api" worktree add -qb fix/auth "$demo/api-auth"
./checkup.sh --project "$demo/api" --store "$demo/snapshots" > /dev/null

printf 'SESSION_TIMEOUT = 600\n' > "$demo/api-auth/auth.py"
./checkup.sh --project "$demo/api" --store "$demo/snapshots" --no-save
```

The summary should show `clean` on `main` and `.M 'auth.py'` on `fix/auth`. The directory name, commit ID, and times will vary. Use `--project /path/to/checkout` to check one of your own repositories.

### Other commands

```sh
./checkup.sh                                      # Check all layers and save their snapshots
./checkup.sh machine --no-save                    # Show system changes since the last snapshot
./checkup.sh projects --root ~/Projects --root ~/src
./checkup.sh --project ~/src/api --json           # Print and save the full repository snapshot
```

Text reports have three sections. **Changes** lists differences from the previous snapshot. **Needs attention** lists current findings, including ones that persist across runs. **Summary** gives one line per item. Both JSON modes save a snapshot by default. Add `--no-save` to keep the current baseline.

## Reading the JSON report

With `--report-json`, each top-level key names a layer. The `projects` object contains the following fields.

| Field | Meaning |
| --- | --- |
| `scope` | The selected repository or set of project roots. A repository and its linked worktrees share a baseline, including worktrees outside the project roots. |
| `baseline` | `first` for a new scope, `compared` after a comparison, `schema_changed` if the previous snapshot used a different schema, or `unavailable` if collection failed for the layer. |
| `collected_at`, `previous_at` | Collection times with UTC offsets. `previous_at` is `null` on the first run. |
| `changes` | Added and removed items, changed fields with their previous and current values, and checks that failed or recovered. This is `null` when there was no comparison. |
| `attention`, `errors` | Current findings and collection failures, keyed by path. If the whole layer fails, `errors.projects` gives the reason. |
| `worktrees` | Branch, HEAD, and working tree status, keyed by absolute checkout path. The report includes dirty worktrees, repositories with linked worktrees, and every checkout of an explicitly selected repository. |

Field paths are arrays. In `["tracked_paths", "src/main.py", "xy"]`, the filename is a single element. Git's two-character `xy` code describes the index first and the working tree second. For example, `.M` means an unstaged modification and `M.` means a staged modification. Renames and copies also record the original path in `from`.

Each worktree in the report shows up to ten changed tracked paths and ten untracked paths. When the tracked list is truncated, `tracked_total` gives the full count. The untracked count includes individual files even when the preview lists their parent directory. Use `--json` for the full snapshot, including every changed tracked path.

## What Checkup inspects

**Projects.** For each checkout, Checkup records HEAD, branch, last commit, remote names, file status, upstream divergence, unpushed commits on other branches, stashes, and build artifact sizes. Ahead and behind counts reflect the last fetch. It also reports directories without a Git repository and flags build artifacts totaling at least 1 GiB.

**Machine.** The system checks target Fedora and GNOME. They cover the OS and kernel, session type, SELinux, Secure Boot, the NVIDIA driver, filesystem usage, failed systemd units, and enabled GNOME extensions. Package checks cover enabled DNF repositories, installed RPMs missing from those repositories, cached update counts, Flatpak apps, and the availability of the snap command. Home directory checks report large hidden directories and inspect links in `~/.local/bin`.

Network checks group non-loopback listeners by protocol, port, and address class. They count ephemeral TCP listeners and omit ephemeral UDP sockets. Firewall checks report active zones and show which interfaces and NetworkManager profiles inherit the default zone. Checkup flags a default zone that accepts all traffic or opens at least 1,000 ports through explicit port rules.

**Planned agent checks.** The planned `agents` layer would report Codex, Claude Code, and Paseo versions, registered MCP servers, usage, and reset times.

## Configuration and storage

The optional config file lives at `${XDG_CONFIG_HOME:-~/.config}/checkup/config.json`. Use `--config FILE` to read another file.

```json
{
  "projects": {"roots": ["~/Projects", "~/src"]},
  "machine": {
    "extension_allowlist": ["background-logo@fedorahosted.org"],
    "allow_flatpak": false,
    "allow_snap": false
  }
}
```

Project roots default to `~/Projects` on a new installation. If the original default directory `~/프로젝트` exists, Checkup continues to use it. Explicit roots in the config or on the command line take precedence. Machine policies apply only when configured. The snapshot includes the policy in effect when the check ran.

Snapshots live under `${XDG_STATE_HOME:-~/.local/state}/checkup/`. Override this with `--store DIR`. Each layer writes its latest snapshot to `<layer>.json` and a uniquely named copy to `history/<layer>/`. A lock serializes comparisons and saves, including runs started in the same second.

Snapshots and reports can include hostnames, absolute paths, untracked filenames, and network profile names. Keep your snapshot store outside a repository you plan to publish.

The `projects` layer keeps a baseline per host and scope under `scopes/projects/`. Root paths are resolved and sorted, so reordering `--root` arguments reuses the same baseline. Switching scopes preserves each scope's history. After upgrading from snapshots that lack scope information, the first save establishes a baseline for that scope.

## Collection behavior

Checkup uses the Python 3 standard library and local command-line tools. It inspects repositories and system settings without applying fixes or invoking sudo.

- Git runs with `GIT_OPTIONAL_LOCKS=0`, `GIT_NO_LAZY_FETCH=1`, and `core.fsmonitor=false`. Checkup strips inherited `GIT_*` environment variables, skips split indexes because reading them updates the shared index timestamp, and records only remote names because URLs can contain credentials. A repository's clean filter, such as Git LFS, can still run during `git status`.
- System checks query tools such as `df`, `ss`, `systemctl`, `firewall-cmd`, `nmcli`, and `dnf5` under the C locale. DNF runs with `-C` to use its existing cache and writes its query log to a temporary state directory. Checkup rounds size readings and reports disk usage in five-percentage-point increments to keep small fluctuations out of the diff.
- A failed item or group produces an error while the remaining checks continue. If an entire layer fails, Checkup exits with status 1 and keeps that layer's previous baseline. Changes in collection status appear as a single failure or recovery. A change in snapshot schema starts a new baseline on the next save.

Each layer defines `NAME`, `collect(config)`, `attention(item)`, and `summary(item)` and is registered in [the CLI entry point](checkup/__main__.py). Collection stores observations. Checkup evaluates findings when it builds the report, so changing a warning rule does not require rewriting history.

## Tests

```sh
python3 -m unittest discover -s tests
```

The project tests use temporary Git repositories to exercise file status, linked worktrees, scoped baselines, and read-only collection. The machine tests use sample command output and simulated failures to check parsing, policy rules, and error handling.
