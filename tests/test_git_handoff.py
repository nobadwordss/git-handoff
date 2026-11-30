import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from git_handoff import core, projects
from git_handoff.__main__ import main

# git-handoff reports resolved paths. On macOS the temp directory (/var/folders/...) is a symlink
# into /private, so create every temporary directory under the resolved path.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())


def git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def make_repo(path: Path, files=("a.txt",)):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    for f in files:
        (path / f).write_text("x\n")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "first commit")


class CoreTests(unittest.TestCase):
    def test_app_dir_prefers_new_name_and_keeps_legacy_data(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}):
            base = Path(tmp)
            self.assertEqual(core.default_store(), base / "git-handoff")
            (base / "checkup").mkdir()
            self.assertEqual(core.default_store(), base / "git-handoff")  # unrelated "checkup" dir is ignored
            (base / "checkup" / "history").mkdir()
            self.assertEqual(core.default_store(), base / "checkup")
            (base / "git-handoff").mkdir()
            self.assertEqual(core.default_store(), base / "git-handoff")

    def test_diff_reports_added_removed_and_nested_changes(self):
        old = {"a": {"x": 1, "n": {"k": 1}}, "gone": {"x": 1}}
        new = {"a": {"x": 1, "n": {"k": 2}}, "fresh": {"x": 1}}
        d = core.diff(old, new)
        self.assertEqual(d["added"], ["fresh"])
        self.assertEqual(d["removed"], ["gone"])
        self.assertEqual(d["changed"], {"a": [("n.k", 1, 2)]})

    def test_error_transition_is_one_line_not_mass_removal(self):
        ok = {"fw": {"kind": "firewall", "data": {"a": 1, "b": 2}}}
        err = {"fw": {"kind": "error", "error": "boom"}}
        self.assertEqual(core.diff(ok, err)["status"], {"fw": "failed"})
        self.assertEqual(core.diff(ok, err)["changed"], {})
        self.assertEqual(core.diff(err, ok)["status"], {"fw": "recovered"})

    def test_older_schema_is_not_diffed(self):
        import types
        layer = types.SimpleNamespace(NAME="x", attention=lambda i: [], summary=lambda i: "")
        old = core.make_snapshot("x", {"a": {"origin": "u"}}) | {"schema": 1}
        report = core.render(layer, core.make_snapshot("x", {"a": {"remotes": []}}), old)
        self.assertIn("uses a different schema", report)
        self.assertNotIn("origin", report)

    def test_same_second_saves_do_not_overwrite_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            snap = core.make_snapshot("projects", {"a": {"x": 1}})
            core.save(store, snap)
            core.save(store, snap)
            self.assertEqual(len(list((store / "history" / "projects").iterdir())), 2)
            self.assertEqual([p.name for p in store.iterdir() if p.name.endswith(".tmp")], [])

    def test_save_keeps_history_and_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            snap = core.make_snapshot("projects", {"a": {"x": 1}})
            core.save(store, snap)
            self.assertEqual(core.load_latest(store, "projects")["items"], {"a": {"x": 1}})
            self.assertEqual(len(list((store / "history" / "projects").iterdir())), 1)


class ProjectsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "projects"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self):
        return projects.collect({"roots": [str(self.root)]})

    def test_default_root_for_new_and_existing_installations(self):
        # A separate home keeps "Projects" apart from self.root ("projects") on case-insensitive filesystems.
        home = Path(self.tmp.name) / "home"
        home.mkdir()
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(projects._selection({})["roots"], [str(home / "Projects")])
            (home / "Projects").mkdir()
            legacy = home / "프로젝트"
            legacy.mkdir()
            self.assertEqual(projects._selection({})["roots"], [str(legacy)])
            self.assertEqual(projects._selection({"roots": [str(self.root)]})["roots"], [str(self.root)])

    def test_clean_repo_without_remote(self):
        make_repo(self.root / "clean")
        item = self.collect()[str(self.root / "clean")]
        self.assertEqual(item["kind"], "git")
        self.assertEqual(item["branch"], "main")
        self.assertEqual(item["last_commit"]["subject"], "first commit")
        self.assertEqual(item["changes"], {"staged": 0, "modified": 0, "deleted": 0, "conflicted": 0, "untracked": 0})
        self.assertEqual(projects.attention(item), ["No Git remotes configured"])

    def test_dirty_repo_counts_and_flags(self):
        repo = self.root / "dirty"
        make_repo(repo, files=("a.txt", "b.txt", "c.txt"))
        (repo / "a.txt").write_text("changed\n")
        (repo / "b.txt").unlink()
        (repo / "c.txt").write_text("staged\n")
        git(repo, "add", "c.txt")
        (repo / "gui").mkdir()
        (repo / "gui" / "app.js").write_text("x")
        (repo / "gui" / "style.css").write_text("x")
        (repo / "notes.md").write_text("x")
        item = self.collect()[str(self.root / "dirty")]
        # three untracked files, shown collapsed as two paths
        self.assertEqual(item["changes"], {"staged": 1, "modified": 1, "deleted": 1, "conflicted": 0, "untracked": 3})
        self.assertEqual(item["untracked_paths"], ["gui/", "notes.md"])
        flags = projects.attention(item)
        self.assertIn("3 untracked files", flags)
        self.assertIn("3 tracked files with uncommitted changes", flags)

    def test_rename_and_odd_names_parse_with_nul_separators(self):
        repo = self.root / "renames"
        make_repo(repo, files=("old name.txt", "keep.txt"))
        git(repo, "mv", "old name.txt", "new\tname.txt")
        (repo / 'quote"d.md').write_text("x")
        item = self.collect()[str(self.root / "renames")]
        self.assertEqual(item["changes"], {"staged": 1, "modified": 0, "deleted": 0, "conflicted": 0, "untracked": 1})
        self.assertEqual(item["untracked_paths"], ['quote"d.md'])
        self.assertEqual(item["tracked_paths"], {"new\tname.txt": {"xy": "R.", "from": "old name.txt"}})

    def test_inherited_git_env_does_not_redirect_collection(self):
        a, b = self.root / "a", self.root / "b"
        make_repo(a)
        make_repo(b, files=("b1.txt", "b2.txt"))
        (b / "untracked.txt").write_text("x")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(a / ".git"), "GIT_WORK_TREE": str(a)}):
            items = self.collect()
        self.assertEqual(items[str(a)]["changes"]["untracked"], 0)
        self.assertEqual(items[str(b)]["changes"]["untracked"], 1)

    def test_split_index_repo_is_skipped(self):
        repo = self.root / "split"
        make_repo(repo)
        git(repo, "update-index", "--split-index")
        for p in (repo / ".git").glob("sharedindex.*"):
            os.utime(p, (1, 1))
        indexes = {p: p.stat().st_mtime_ns for p in (repo / ".git").glob("sharedindex.*")}
        self.assertTrue(indexes)
        item = self.collect()[str(self.root / "split")]
        self.assertEqual(item["kind"], "error")
        self.assertIn("split index", item["error"])
        self.assertEqual(indexes, {p: p.stat().st_mtime_ns for p in indexes})

    def test_upstream_only_remote_is_not_local_only(self):
        remote = Path(self.tmp.name) / "up.git"
        git(Path(self.tmp.name), "init", "-q", "--bare", "-b", "main", str(remote))
        repo = self.root / "fork"
        make_repo(repo)
        git(repo, "remote", "add", "upstream", str(remote))
        git(repo, "push", "-q", "-u", "upstream", "main")
        item = self.collect()[str(self.root / "fork")]
        self.assertEqual(item["remotes"], ["upstream"])
        self.assertNotIn("No Git remotes configured", projects.attention(item))
        self.assertNotIn("origin", item)

    def test_missing_root_raises(self):
        with self.assertRaises(projects.RootMissing):
            projects.collect({"roots": [str(self.root / "unplugged")]})

    def test_separate_git_dir_keeps_checkout_path_as_item_key(self):
        repo = self.root / "separate"
        metadata = Path(self.tmp.name) / "git-metadata"
        git(self.root, "init", "-q", "-b", "main", "--separate-git-dir", str(metadata), str(repo))
        (repo / "untracked.txt").write_text("local edit")
        item = self.collect()[str(repo)]
        self.assertEqual(item["kind"], "git")
        self.assertEqual(item["untracked_paths"], ["untracked.txt"])

    def test_status_does_not_touch_index(self):
        repo = self.root / "ro"
        make_repo(repo)
        index = repo / ".git" / "index"
        os.utime(repo / "a.txt", (1, 1))  # stat change that a normal `git status` would refresh
        before = index.stat().st_mtime_ns
        self.collect()
        self.assertEqual(index.stat().st_mtime_ns, before)

    def test_tracking_ahead_and_unpushed_branches(self):
        remote = Path(self.tmp.name) / "remote.git"
        git(Path(self.tmp.name), "init", "-q", "--bare", "-b", "main", str(remote))
        repo = self.root / "tracked"
        make_repo(repo)
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "-q", "-u", "origin", "main")
        (repo / "a.txt").write_text("2\n")
        git(repo, "commit", "-qam", "second")
        git(repo, "switch", "-q", "-c", "local-only")
        item = self.collect()[str(self.root / "tracked")]
        self.assertEqual(item["branch"], "local-only")
        self.assertIsNone(item["upstream"])
        self.assertEqual(item["branches"]["unpushed"], {"main": 1})
        self.assertEqual(item["branches"]["no_upstream"], ["local-only"])
        flags = projects.attention(item)
        self.assertIn("Branch 'local-only' has no upstream", flags)
        self.assertIn("Other branches ahead of their upstream: main (+1)", flags)

    def test_plain_dir_and_artifacts(self):
        plain = self.root / "plain"
        (plain / "sub" / "node_modules").mkdir(parents=True)
        (plain / "sub" / "node_modules" / "big.bin").write_bytes(b"\0" * (3 * 1024 * 1024))
        item = self.collect()[str(self.root / "plain")]
        self.assertEqual(item["kind"], "plain")
        self.assertEqual(item["artifacts_mib"], {"sub/node_modules": 3})
        self.assertIn("No Git repository in this directory", projects.attention(item))

    def test_mib_rounding_hides_small_churn(self):
        self.assertEqual(projects._mib(6610 * 1024 * 1024), projects._mib(6640 * 1024 * 1024))


class CliTests(unittest.TestCase):
    def test_second_run_reports_only_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = Path(tmp) / "p", Path(tmp) / "store"
            make_repo(root / "one")
            args = ["projects", "--root", str(root), "--store", str(store), "--config", str(Path(tmp) / "none.json")]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(args + ["--save"])
            self.assertIn("First snapshot", out.getvalue())
            (root / "one" / "new.txt").write_text("x")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(args + ["--no-save"])
            report = out.getvalue()
            self.assertIn("changes.untracked: 0 → 1", report)
            self.assertIn("untracked_paths: [] → [new.txt]", report)
            self.assertEqual(len(list((store / "history" / "projects").iterdir())), 1)

    def test_missing_root_is_reported_and_not_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, store = Path(tmp) / "p", Path(tmp) / "store"
            make_repo(root / "one")
            base = ["projects", "--store", str(store), "--config", str(Path(tmp) / "none.json")]
            with contextlib.redirect_stdout(io.StringIO()):
                main(base + ["--save", "--root", str(root)])
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = main(base + ["--save", "--root", str(Path(tmp) / "unplugged")])
            self.assertEqual(rc, 1)
            self.assertIn("collection failed", err.getvalue())
            self.assertIn(str(root / "one"), core.load_latest(store, "projects")["items"])  # baseline kept

    def test_json_output_is_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "p"
            make_repo(root / "one")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(["projects", "--root", str(root), "--no-save", "--json", "--config", str(Path(tmp) / "none.json")])
            snap = json.loads(out.getvalue())["projects"]
            self.assertEqual(snap["layer"], "projects")
            self.assertIn(str(root / "one"), snap["items"])

    def test_machine_layer_runs_by_default_only_on_linux(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            args = ["--root", str(root), "--report-json", "--no-save", "--config", str(Path(tmp) / "none.json"),
                    "--store", str(Path(tmp) / "store")]
            out = io.StringIO()
            with mock.patch("sys.platform", "darwin"), contextlib.redirect_stdout(out):
                self.assertEqual(main(args), 0)
            self.assertEqual(list(json.loads(out.getvalue())), ["projects"])


class ProjectReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "one" / "projects"
        self.repo = self.root / "demo"
        self.store = self.base / "store"
        make_repo(self.repo, ("a.txt", "b.txt"))

    def cli(self, *args, code=0):
        # These tests describe consecutive runs, so save unless a call says --no-save.
        save = [] if "--no-save" in args else ["--save"]
        script = Path(__file__).resolve().parents[1] / "git-handoff"
        result = subprocess.run([script, "--config", self.base / "no-config", "--store", self.store, *save, *args],
                                cwd=self.repo, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def report(self, *args, code=0):
        return json.loads(self.cli("projects", "--report-json", *args, code=code))["projects"]

    def test_no_selection_inside_checkout_inspects_that_checkout(self):
        (self.repo / "sub").mkdir()
        result = subprocess.run([Path(__file__).resolve().parents[1] / "git-handoff", "--config", self.base / "no-config",
                                 "--store", self.store, "--report-json", "--no-save"],
                                cwd=self.repo / "sub", text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(list(report), ["projects"])
        self.assertEqual(report["projects"]["scope"], {"project": str(self.repo.resolve())})

    def test_tracked_file_swap_is_visible_in_both_reports(self):
        (self.repo / "a.txt").write_text("first edit")
        first = self.report("--project", ".")
        self.assertEqual(first["baseline"], "first")
        self.assertIsNone(first["changes"])
        self.assertIn("1 tracked file with uncommitted changes", first["attention"][str(self.repo)])
        self.assertEqual(first["worktrees"][str(self.repo)]["tracked_paths"], {"a.txt": {"xy": ".M"}})
        (self.repo / "a.txt").write_text("x\n")
        (self.repo / "b.txt").write_text("different edit")
        second = self.report("--project", self.repo, "--no-save")
        rows = second["changes"]["changed"][str(self.repo)]
        self.assertEqual(rows, [
            {"field": ["tracked_paths", "a.txt", "xy"], "before": ".M", "after": None},
            {"field": ["tracked_paths", "b.txt", "xy"], "before": None, "after": ".M"},
        ])
        text = self.cli("projects", "--project", ".", "--no-save")
        self.assertIn("Git no longer lists 'a.txt' as changed (was .M)", text)
        self.assertIn("'b.txt' now has uncommitted changes (.M)", text)
        self.assertEqual(len(list((self.store / "history/projects").iterdir())), 1)

    def test_external_worktree_reports_its_own_branch_and_dirty_files(self):
        tree = self.base / "external worktree"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(tree))
        first = self.report("--root", self.root)
        self.assertFalse(first["worktrees"][str(tree)]["dirty"])
        (tree / "b.txt").write_text("linked work")
        second = self.report("--root", self.root)
        self.assertEqual(set(second["changes"]["changed"]), {str(tree)})
        self.assertFalse(second["worktrees"][str(self.repo)]["dirty"])
        linked = second["worktrees"][str(tree)]
        self.assertEqual((linked["branch"], linked["group"], linked["dirty"]), ("feature", str(self.repo), True))
        self.assertEqual(linked["tracked_paths"], {"b.txt": {"xy": ".M"}})
        self.assertIn("1 tracked file with uncommitted changes", second["attention"][str(tree)])
        text = self.cli("projects", "--root", self.root, "--no-save")
        self.assertIn(f"{tree}: feature @", text)
        self.assertIn(".M 'b.txt'", text)
        self.report("--project", self.repo)
        from_link = self.report("--project", tree, "--no-save")
        self.assertEqual(from_link["baseline"], "compared")
        self.assertEqual(from_link["worktrees"], second["worktrees"])

    def test_unavailable_registered_worktree_is_an_error_and_can_recover(self):
        tree = self.base / "linked"
        away = self.base / "temporarily-away"
        git(self.repo, "worktree", "add", "-q", "--detach", str(tree))
        self.report("--project", ".")
        tree.rename(away)
        report = self.report("--project", ".")
        self.assertEqual(set(report["errors"]), {str(tree)})
        self.assertEqual(report["changes"]["status"], {str(tree): "failed"})
        self.assertEqual(report["changes"]["removed"], [])
        self.assertIn(str(self.repo), report["worktrees"])
        away.rename(tree)
        recovered = self.report("--project", ".")
        self.assertEqual(recovered["errors"], {})
        self.assertEqual(recovered["changes"]["status"], {str(tree): "recovered"})
        self.assertIsNone(recovered["worktrees"][str(tree)]["branch"])

    def test_root_switch_and_same_named_projects_have_independent_baselines(self):
        other = self.base / "two" / "projects"
        (other / "demo").mkdir(parents=True)
        self.report("--root", self.root)
        switched = self.report("--root", other)
        self.assertEqual(switched["baseline"], "first")
        self.assertIsNone(switched["changes"])
        combined = json.loads(self.cli("projects", "--json", "--root", self.root, "--root", other))["projects"]
        self.assertEqual({p: item["kind"] for p, item in combined["items"].items()},
                         {str(self.repo): "git", str(other / "demo"): "plain"})
        alias = self.base / "alias"
        alias.symlink_to(self.root)
        same = self.report("--root", other, "--root", alias, "--root", self.root)
        self.assertEqual(same["baseline"], "compared")
        self.assertFalse(any(same["changes"].values()))
        (self.repo / "a.txt").write_text("after switching roots")
        resumed = self.report("--root", self.root)
        self.assertEqual(resumed["changes"]["removed"], [])
        self.assertEqual(set(resumed["changes"]["changed"]), {str(self.repo)})

    def test_project_selector_isolates_collection_and_comparison(self):
        sibling = self.root / "sibling"
        make_repo(sibling)
        self.report("--root", self.root)
        raw = json.loads(self.cli("--project", ".", "--json", "--no-save"))
        self.assertEqual(set(raw), {"projects"})
        self.assertEqual(set(raw["projects"]["items"]), {str(self.repo)})
        self.assertNotIn("changes", raw["projects"])
        only = self.report("--project", ".")
        self.assertEqual(only["baseline"], "first")
        self.assertEqual(set(only["worktrees"]), {str(self.repo)})
        (sibling / "a.txt").write_text("sibling edit")
        full = self.report("--root", self.root)
        self.assertEqual(set(full["changes"]["changed"]), {str(sibling)})
        self.assertFalse(any(self.report("--project", ".")["changes"].values()))

    def test_legacy_snapshot_and_layer_failure_do_not_create_false_removals(self):
        legacy = core.make_snapshot("projects", {"demo": {"kind": "plain"}})
        core.save(self.store, legacy)
        first = self.report("--root", self.root)
        self.assertIsNone(first["changes"])
        error = self.report("--root", self.base / "missing", code=1)
        self.assertEqual(error["baseline"], "unavailable")
        self.assertIn("Project root not found", error["errors"]["projects"])
        self.assertFalse(any(self.report("--root", self.root, "--no-save")["changes"].values()))
        self.assertEqual(len(list((self.store / "history/projects").iterdir())), 2)

    def test_staged_and_unstaged_edits_count_one_file_and_preserve_odd_paths(self):
        name = os.fsdecode(b"odd\r\n\xff.name")
        path = self.repo / name
        try:
            path.write_text("staged")
        except OSError:
            # macOS (APFS) rejects names that are not valid UTF-8; keep the CR/LF case.
            name = "odd\r\n.name"
            path = self.repo / name
            path.write_text("staged")
        git(self.repo, "add", name)
        path.write_text("unstaged")
        report = self.report("--project", ".")
        self.assertEqual(report["worktrees"][str(self.repo)]["tracked_paths"], {name: {"xy": "AM"}})
        self.assertIn("1 tracked file with uncommitted changes", report["attention"][str(self.repo)])
        self.assertFalse(any(self.report("--project", ".")["changes"].values()))

    def test_report_limits_current_file_preview_and_snapshot_keeps_every_path(self):
        self.report("--project", ".")
        names = [f"new.{i:02}.txt" for i in range(12)]
        for name in names:
            (self.repo / name).write_text(name)
        git(self.repo, "add", *names)
        report = self.report("--project", ".", "--no-save")
        tree = report["worktrees"][str(self.repo)]
        self.assertEqual(tree["tracked_total"], len(names))
        self.assertEqual(sorted(tree["tracked_paths"]), names[:10])
        changed = report["changes"]["changed"][str(self.repo)]
        self.assertEqual([r["field"][1] for r in changed if r["field"][0] == "tracked_paths"], names)
        raw = json.loads(self.cli("--project", ".", "--json", "--no-save"))
        self.assertEqual(sorted(raw["projects"]["items"][str(self.repo)]["tracked_paths"]), names)

    def test_conflict_has_a_path_and_index_worktree_status(self):
        git(self.repo, "switch", "-qc", "other")
        (self.repo / "a.txt").write_text("other\n")
        git(self.repo, "commit", "-qam", "other")
        git(self.repo, "switch", "-q", "main")
        (self.repo / "a.txt").write_text("main\n")
        git(self.repo, "commit", "-qam", "main")
        with self.assertRaises(subprocess.CalledProcessError) as conflict:
            git(self.repo, "merge", "--no-edit", "other")
        self.assertEqual(conflict.exception.returncode, 1)
        tree = self.report("--project", ".", "--no-save")["worktrees"][str(self.repo)]
        self.assertEqual(tree["tracked_paths"], {"a.txt": {"xy": "UU"}})


if __name__ == "__main__":
    unittest.main()


class OverlapTests(unittest.TestCase):
    """Files changed in more than one worktree of a repository, in ways that can conflict on merge."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.main = self.base / "api"
        make_repo(self.main, ("auth.py", "readme.md"))

    def worktree(self, name, branch, start="main"):
        path = self.base / name
        git(self.main, "worktree", "add", "-q", "-b", branch, str(path), start)
        return path

    def report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["projects", "--project", str(self.main), "--report-json", "--no-save",
                         "--store", str(self.base / "store"), "--config", str(self.base / "none.json")])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())["projects"]

    def test_uncommitted_edit_and_commit_on_another_branch_overlap(self):
        auth = self.worktree("api-auth", "fix/auth")
        session = self.worktree("api-session", "feat/session")
        (auth / "auth.py").write_text("committed\n")
        git(auth, "commit", "-qam", "edit auth")
        (session / "auth.py").write_text("uncommitted\n")
        (session / "readme.md").write_text("only here\n")
        report = self.report()
        self.assertEqual(report["overlaps"], [{"group": str(self.main), "path": "auth.py", "worktrees": {
            str(auth): {"changes": "committed", "conflicts_with": [str(session)]},
            str(session): {"changes": "uncommitted", "conflicts_with": [str(auth)]},
        }}])
        self.assertEqual(report["attention"][str(session)][0],
                         "Overlaps with other worktrees: 'auth.py' also changed on fix/auth (committed)")

    def test_main_checkout_edit_overlaps_with_branch_commit(self):
        auth = self.worktree("api-auth", "fix/auth")
        (auth / "auth.py").write_text("committed\n")
        git(auth, "commit", "-qam", "edit auth")
        (self.main / "auth.py").write_text("uncommitted on main\n")
        self.assertEqual([o["path"] for o in self.report()["overlaps"]], ["auth.py"])

    def test_branches_sharing_the_same_commit_do_not_overlap(self):
        auth = self.worktree("api-auth", "fix/auth")
        (auth / "auth.py").write_text("committed\n")
        git(auth, "commit", "-qam", "edit auth")
        self.worktree("api-follow", "fix/auth-followup", "fix/auth")
        self.assertEqual(self.report()["overlaps"], [])

    def test_different_files_and_merged_branches_do_not_overlap(self):
        auth = self.worktree("api-auth", "fix/auth")
        session = self.worktree("api-session", "feat/session")
        (auth / "auth.py").write_text("committed\n")
        git(auth, "commit", "-qam", "edit auth")
        (session / "readme.md").write_text("different file\n")
        self.assertEqual(self.report()["overlaps"], [])
        git(self.main, "merge", "-q", "--ff-only", "fix/auth")
        (session / "auth.py").write_text("edit after the merge\n")
        self.assertEqual(self.report()["overlaps"], [])  # fix/auth no longer differs from main

    def test_new_commit_is_described_in_changes(self):
        auth = self.worktree("api-auth", "fix/auth")
        store = ["--store", str(self.base / "store"), "--config", str(self.base / "none.json")]
        with contextlib.redirect_stdout(io.StringIO()):
            main(["projects", "--project", str(self.main), "--save", *store])
        (auth / "auth.py").write_text("committed\n")
        git(auth, "commit", "-qam", "edit auth")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["projects", "--project", str(self.main), "--no-save", *store])
        self.assertIn("'auth.py' is now changed in commits on this branch", out.getvalue())


def run_main(*args, cwd=None, env=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        if cwd is not None:  # contextlib.chdir needs Python 3.11
            stack.callback(os.chdir, os.getcwd())
            os.chdir(cwd)
        stack.enter_context(mock.patch.dict(os.environ, env or {}))
        code = main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class SaveAndStartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "api"
        make_repo(self.repo)
        self.store = self.base / "store"
        self.opts = ["--store", self.store, "--config", self.base / "none.json"]

    def test_plain_run_is_read_only_and_save_is_explicit(self):
        code, out, _ = run_main(*self.opts, cwd=self.repo)
        self.assertEqual(code, 0)
        self.assertIn("Run with --save to record this as the baseline", out)
        self.assertFalse(self.store.exists())
        code, out, _ = run_main("--save", *self.opts, cwd=self.repo)
        self.assertIn("Saved snapshot to", out)
        (self.repo / "new.txt").write_text("x")
        run_main(*self.opts, cwd=self.repo)
        code, out, _ = run_main(*self.opts, cwd=self.repo)
        self.assertIn("changes.untracked: 0 → 1", out)  # the plain run in between did not move the baseline

    def test_start_reports_then_saves_for_the_checkout_only(self):
        (self.repo / "sub").mkdir()
        code, out, _ = run_main("start", *self.opts, cwd=self.repo / "sub", env={"CLAUDE_PROJECT_DIR": ""})
        self.assertEqual(code, 0)
        self.assertIn("First snapshot for this scope", out)
        self.assertNotIn("Saved snapshot", out)
        (self.repo / "new.txt").write_text("x")
        code, out, _ = run_main("start", *self.opts, cwd=self.base, env={"CLAUDE_PROJECT_DIR": str(self.repo)})
        self.assertIn("changes.untracked: 0 → 1", out)
        code, out, _ = run_main("start", *self.opts, cwd=self.repo)
        self.assertIn("No changes.", out)

    def test_start_outside_a_checkout_prints_nothing(self):
        outside = self.base / "outside"
        outside.mkdir()
        code, out, err = run_main("start", *self.opts, cwd=outside, env={"CLAUDE_PROJECT_DIR": ""})
        self.assertEqual((code, out, err), (0, "", ""))
        self.assertFalse(self.store.exists())

    def test_start_report_json(self):
        code, out, _ = run_main("start", "--report-json", *self.opts, cwd=self.repo, env={"CLAUDE_PROJECT_DIR": ""})
        self.assertEqual(json.loads(out)["projects"]["baseline"], "first")


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.env = {"HOME": str(self.base / "home"), "CLAUDE_CONFIG_DIR": "", "CODEX_HOME": ""}
        self.claude = self.base / "home" / ".claude" / "settings.json"
        self.codex = self.base / "home" / ".codex" / "AGENTS.md"

    def setup(self, *args, cwd=None):
        return run_main("setup", *args, cwd=cwd or self.base, env=self.env)

    def test_claude_hook_is_added_once_and_keeps_other_settings(self):
        self.claude.parent.mkdir(parents=True)
        self.claude.write_text(json.dumps({"model": "opus", "hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": "echo hi"}]}]}}))
        self.assertEqual(self.setup("claude")[0], 0)
        self.assertIn("Nothing changed", self.setup("claude")[1])
        settings = json.loads(self.claude.read_text())
        self.assertEqual(settings["model"], "opus")
        self.assertEqual(settings["hooks"]["SessionStart"], [
            {"hooks": [{"type": "command", "command": "echo hi"}]},
            {"matcher": "startup|resume", "hooks": [{"type": "command", "command": "git handoff start"}]},
        ])
        self.assertEqual(self.setup("claude", "--remove")[0], 0)
        self.assertEqual(json.loads(self.claude.read_text()),
                         {"model": "opus", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}})

    def test_claude_creates_settings_and_remove_leaves_an_empty_object(self):
        self.setup("claude")
        self.assertEqual(json.loads(self.claude.read_text())["hooks"]["SessionStart"][0]["hooks"][0]["command"],
                         "git handoff start")
        self.setup("claude", "--remove")
        self.assertEqual(json.loads(self.claude.read_text()), {})

    def test_claude_invalid_settings_are_left_untouched(self):
        self.claude.parent.mkdir(parents=True)
        self.claude.write_text("{not json")
        code, _, err = self.setup("claude")
        self.assertEqual(code, 1)
        self.assertIn("Nothing was changed", err)
        self.assertEqual(self.claude.read_text(), "{not json")

    def test_codex_section_is_added_once_and_removed_cleanly(self):
        self.codex.parent.mkdir(parents=True)
        self.codex.write_text("# My rules\n\nBe brief.\n")
        self.setup("codex")
        self.setup("codex")
        text = self.codex.read_text()
        self.assertEqual(text.count("git-handoff:start"), 1)
        self.assertTrue(text.startswith("# My rules\n\nBe brief.\n\n<!-- git-handoff:start -->"))
        self.setup("codex", "--remove")
        self.assertEqual(self.codex.read_text(), "# My rules\n\nBe brief.\n")

    def test_repo_setup_writes_into_the_checkout(self):
        repo = self.base / "api"
        make_repo(repo)
        (repo / "sub").mkdir()
        code, out, _ = self.setup("claude", "--repo", cwd=repo / "sub")
        self.assertEqual(code, 0)
        self.assertTrue((repo / ".claude" / "settings.json").exists())
        self.assertIn("Commit .claude/settings.json", out)
        self.assertFalse(self.claude.exists())
        self.setup("codex", "--repo", cwd=repo)
        self.assertIn("git handoff start", (repo / "AGENTS.md").read_text())

    def test_repo_setup_outside_a_checkout_fails(self):
        with self.assertRaises(SystemExit):
            self.setup("codex", "--repo")
