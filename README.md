# git-handoff

**Show your coding agent what changed across Git worktrees since its last session, and which files another worktree is changing too.**

[English](./README.md) | [한국어](./README.ko.md)

![Two worktrees edit auth.py: fix/auth commits a change while feat/session edits the same file, and git handoff reports the overlap on both.](docs/demo.gif)

When several agents work in parallel worktrees, each new session starts blind. It doesn't know that another worktree picked up uncommitted edits, that a branch moved, or that commits were never pushed. `git handoff` snapshots a repository and all of its worktrees at the start of each agent session, then reports what changed since the previous one.

It also warns when two worktrees change the same file. In the example below, one agent committed a new timeout to `auth.py` on `fix/auth` while another is editing the same file on `feat/session`. That merge conflict shows up now instead of at merge time.

```console
$ git handoff
# projects — 2026-11-30T13:37:12+09:00 (3 items)

## Changes since 2026-11-30T09:00:00+09:00
- /tmp/demo/api-auth
  - 'auth.py' is now changed in commits on this branch
  - head: ba43a96 → 91db20d
  - last_commit.subject: Set the session timeout → Shorten the session timeout
- /tmp/demo/api-session
  - changes.modified: 0 → 1
  - 'auth.py' now has uncommitted changes (.M)

## Needs attention
- /tmp/demo/api: No Git remotes configured
- /tmp/demo/api-auth: Overlaps with other worktrees: 'auth.py' also changed on feat/session (uncommitted) · No Git remotes configured
- /tmp/demo/api-session: Overlaps with other worktrees: 'auth.py' also changed on fix/auth (committed) · 1 tracked file with uncommitted changes · No Git remotes configured

## Summary
- /tmp/demo/api: main @ ba43a96 · last commit 2026-11-30 · clean
- /tmp/demo/api-auth: fix/auth @ 91db20d · last commit 2026-11-30 · clean
- /tmp/demo/api-session: feat/session @ ba43a96 · last commit 2026-11-30 · 1 changed file · .M 'auth.py'
```

- **Overlap warnings.** Files changed in more than one worktree, whether committed on a branch or still uncommitted.
- **Two-command setup.** `pipx install`, then `git handoff setup claude` or `setup codex`.
- **Read-only.** It never modifies your repositories, runs no fixes and never asks for sudo. Only `setup` writes, and only to the agent settings file it names.
- **Zero dependencies.** Python 3.10+ standard library and Git.
- **Text for you, JSON for agents.** `--report-json` gives changes, findings and per-worktree state in one object.

## Quick start

```sh
pipx install git+https://github.com/nobadwordss/git-handoff
git handoff setup claude      # or: git handoff setup codex
```

That's it. Every new agent session now starts with a report of what changed since the last session, in any repository.

To look yourself, run `git handoff` inside a repository. Like `git status`, it only reads: it never moves the baseline your agents compare against.

## Connect your coding agent

| Command | What it does |
| --- | --- |
| `git handoff setup claude` | Adds a `SessionStart` hook to `~/.claude/settings.json`. Claude Code runs `git handoff start` in every new or resumed session and adds the report to the session context. |
| `git handoff setup codex` | Adds a short section to `~/.codex/AGENTS.md` telling Codex to run `git handoff start` at the start of each session. |

Both commands keep everything else in the file, do nothing if they were already run, and can be undone with `--remove`. Add `--repo` to set up only the current repository instead (it writes `.claude/settings.json` or `AGENTS.md` there; commit it so every worktree gets it).

`git handoff start` is the command agents run. It reports what changed in the current repository and its worktrees since the last session, then saves a new baseline. Outside a Git repository it prints nothing, so the global setup is safe everywhere.

<details>
<summary>Set it up by hand instead</summary>

Claude Code, in `~/.claude/settings.json` or a project's `.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [{ "type": "command", "command": "git handoff start" }]
      }
    ]
  }
}
```

Codex or any agent that reads `AGENTS.md`:

```markdown
## Session start (git-handoff)

At the start of each session, run `git handoff start` and read its output before making changes.
```

</details>

## Requirements

Python 3.10 or later and Git with `git worktree list --porcelain -z`.

| | Linux | macOS |
| --- | --- | --- |
| Worktree changes and overlap warnings (`projects`) | Supported | Supported |
| System checks (`machine`) | Fedora with GNOME | Not supported |

The worktree features are tested on Ubuntu and macOS in CI, and have been checked by hand on an Apple Silicon Mac (macOS 26.5, Git 2.56).

**macOS:** the built-in `python3` can be 3.9, which is too old. Install pipx with Homebrew, which brings a current Python, then run the quick start:

```sh
brew install pipx
pipx ensurepath
```

Because the command is named `git-handoff`, Git picks it up as a subcommand. Run it as `git handoff`. Use `git handoff -h` for help; `git handoff --help` asks Git for a man page instead.

To run from a clone without installing, put the clone on your `PATH`. The launcher uses `/usr/bin/python3`; set `GIT_HANDOFF_PYTHON` to use another Python 3.10 or later.

```sh
git clone https://github.com/nobadwordss/git-handoff.git
export PATH="$PWD/git-handoff:$PATH"
```

## Usage

```sh
git handoff                          # Compare with the saved baseline. Changes nothing.
git handoff --save                   # Compare, then save this as the new baseline
git handoff start                    # What agents run: compare, then save (current repository only)
git handoff --report-json            # Changes, findings and worktree state as JSON
git handoff --json                   # Full snapshot as JSON
git handoff --project ~/src/api      # A specific checkout and its linked worktrees
git handoff projects --root ~/Projects --root ~/src   # Every project under these directories
```

Inside a Git checkout, `git handoff` inspects that checkout and its linked worktrees. Outside one, it inspects all projects under your project roots, plus the [machine layer](#extra-machine-layer-fedora--gnome) on Linux.

Text reports have three sections. **Changes** lists differences from the saved baseline. **Needs attention** lists current findings, including ones that persist across runs. **Summary** gives one line per item. Nothing is saved unless you pass `--save` or run `git handoff start`.

### Try it on a throwaway repository

This creates a temporary repository with two worktrees and a separate snapshot store, then changes the same file in both.

```sh
demo=$(mktemp -d)
git init -q -b main "$demo/api"
printf 'SESSION_TIMEOUT = 900\n' > "$demo/api/auth.py"
git -C "$demo/api" add auth.py
git -C "$demo/api" -c user.name=Demo -c user.email=demo@example.invalid \
    -c commit.gpgSign=false commit -qm "Set the session timeout"
git -C "$demo/api" worktree add -qb fix/auth "$demo/api-auth"
git -C "$demo/api" worktree add -qb feat/session "$demo/api-session"
git handoff --project "$demo/api" --store "$demo/snapshots" --save > /dev/null

printf 'SESSION_TIMEOUT = 600\n' > "$demo/api-auth/auth.py"
git -C "$demo/api-auth" -c user.name=Demo -c user.email=demo@example.invalid \
    -c commit.gpgSign=false commit -qam "Shorten the session timeout"
printf 'SESSION_TIMEOUT = 1800\n' > "$demo/api-session/auth.py"
git handoff --project "$demo/api" --store "$demo/snapshots"
```

Both worktrees should report an overlap on `auth.py`.

## What it inspects

For each checkout, git-handoff records HEAD, branch, last commit, remote names, file status, upstream divergence, unpushed commits on other branches, stashes, and build artifact sizes. Ahead and behind counts reflect the last fetch. It also reports directories without a Git repository and flags build artifacts totaling at least 1 GiB.

A repository and its linked worktrees share one baseline, including worktrees outside your project roots.

### Overlaps between worktrees

For every worktree, git-handoff also records the files changed in commits since its branch diverged from the HEAD of the main checkout. A file is reported as an overlap when two worktrees of the same repository both change it, as uncommitted edits or as commits not yet in the main checkout. Branches that carry the same committed version of a file, such as a branch started from another worktree's branch, are not reported against each other unless both also have uncommitted edits. Once a branch is merged into the main checkout, its files no longer count. Untracked files are not compared.

## Reading the JSON report

With `--report-json`, each top-level key names a layer. The `projects` object contains these fields.

| Field | Meaning |
| --- | --- |
| `scope` | The selected repository or set of project roots. |
| `baseline` | `first` for a new scope, `compared` after a comparison, `schema_changed` if the previous snapshot used a different schema, or `unavailable` if collection failed for the layer. |
| `collected_at`, `previous_at` | Collection times with UTC offsets. `previous_at` is `null` on the first run. |
| `changes` | Added and removed items, changed fields with their previous and current values, and checks that failed or recovered. `null` when there was no comparison. |
| `attention`, `errors` | Current findings and collection failures, keyed by path. If the whole layer fails, `errors.projects` gives the reason. |
| `overlaps` | Files changed in more than one worktree. Each entry gives the `path`, the repository `group`, and for every worktree involved its `changes` (`committed`, `uncommitted`, or both) and the worktrees it `conflicts_with`. |
| `worktrees` | Branch, HEAD, and working tree status, keyed by absolute checkout path. Includes dirty worktrees, repositories with linked worktrees, and every checkout of an explicitly selected repository. |

The first report has `"baseline": "first"` and `"changes": null`. On later runs, `attention` still lists files with uncommitted changes even when `changes` is empty.

Field paths are arrays. In `["tracked_paths", "src/main.py", "xy"]`, the filename is a single element. Git's two-character `xy` code describes the index first and the working tree second: `.M` is an unstaged modification and `M.` a staged one. Renames and copies also record the original path in `from`.

Each worktree shows up to ten changed tracked paths and ten untracked paths. When the tracked list is truncated, `tracked_total` gives the full count. Use `--json` for the full snapshot.

git-handoff records Git status, not file contents. If you revert `a.py` and edit `b.py`, both paths appear in the report even though the file count stays the same. Further edits to a file whose status doesn't change produce no new entry.

## Extra: machine layer (Fedora + GNOME)

`git handoff machine` applies the same snapshot-and-compare approach to the local system. These checks target Fedora with GNOME. On other systems the machine layer runs only when you name it, and most checks will report errors.

- **System:** OS and kernel, session type, SELinux, Secure Boot, the NVIDIA driver, filesystem usage, failed systemd units, and enabled GNOME extensions.
- **Packages:** enabled DNF repositories, installed RPMs missing from those repositories, cached update counts, Flatpak apps, and whether the `snap` command is available.
- **Home directory:** large hidden directories and links in `~/.local/bin`.
- **Network:** non-loopback listeners grouped by protocol, port and address class; ephemeral TCP listeners are counted and ephemeral UDP sockets omitted. Firewall checks report active zones and which interfaces and NetworkManager profiles inherit the default zone, and flag a default zone that accepts all traffic or opens at least 1,000 ports through explicit rules.

A planned `agents` layer would report Codex, Claude Code and Paseo versions, registered MCP servers, usage, and reset times.

## Configuration and storage

The optional config file lives at `${XDG_CONFIG_HOME:-~/.config}/git-handoff/config.json`. Use `--config FILE` to read another file.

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

Project roots default to `~/Projects`. If `~/프로젝트` exists, it is used instead. Roots in the config or on the command line take precedence. Machine policies apply only when configured, and each snapshot records the policy in effect.

Snapshots live under `${XDG_STATE_HOME:-~/.local/state}/git-handoff/`. Override this with `--store DIR`. Each layer writes its latest snapshot to `<layer>.json` and a uniquely named copy to `history/<layer>/`. A lock serializes comparisons and saves, including runs started in the same second.

The `projects` layer keeps a baseline per host and scope under `scopes/projects/`. Root paths are resolved and sorted, so reordering `--root` arguments reuses the same baseline.

This project was previously named Checkup. If you already have data under `checkup/` in those directories and nothing under `git-handoff/` yet, it keeps using the old location.

Snapshots and reports can include hostnames, absolute paths, untracked filenames and network profile names. Keep your snapshot store outside any repository you plan to publish.

## Collection behavior

git-handoff uses the Python standard library and local command-line tools.

- Git runs with `GIT_OPTIONAL_LOCKS=0`, `GIT_NO_LAZY_FETCH=1` and `core.fsmonitor=false`. Inherited `GIT_*` environment variables are stripped. Split indexes are skipped because reading them updates the shared index timestamp. Only remote names are recorded, because URLs can contain credentials. A repository's clean filter, such as Git LFS, can still run during `git status`.
- System checks query tools such as `df`, `ss`, `systemctl`, `firewall-cmd`, `nmcli` and `dnf5` under the C locale. DNF runs with `-C` to use its existing cache and writes its query log to a temporary state directory. Size readings are rounded, and disk usage is reported in five-percentage-point steps, to keep small fluctuations out of the diff.
- A failed item or group produces an error while the remaining checks continue. If an entire layer fails, the command exits with status 1 and keeps that layer's previous baseline. A change in snapshot schema starts a new baseline on the next save.

Each layer defines `NAME`, `collect(config)`, `attention(item)` and `summary(item)` and is registered in [the CLI entry point](git_handoff/__main__.py). Snapshots store observations only. Findings are evaluated when the report is built, so changing a warning rule does not require rewriting history.

## Tests

```sh
python3 -m unittest discover -s tests
```

The project tests use temporary Git repositories to exercise file status, linked worktrees, scoped baselines and read-only collection. The machine tests use sample command output and simulated failures to check parsing, policy rules and error handling.

## License

[MIT](./LICENSE)
