#!/usr/bin/env python3
"""Tests of .github/actions/swift-dependencies/swift_dependencies.py.

Run: python3 -I tests/swift-dependencies/test_swift_dependencies.py

Each test uses real git repositories in a temporary folder. A `file://` URL stands for the
network: git reads it through the same fetch as an `https://` URL.
"""

import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent.parent / ".github" / "actions" / "swift-dependencies" / "swift_dependencies.py"

# Write no __pycache__ beside the script, in this repository or in a runner's copy of the action.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("swift_dependencies", SCRIPT)
deps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deps)

# No config of the person who runs the tests, and an identity for the commits.
GIT_ENV = {
    "PATH": os.environ["PATH"],
    "HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(*arguments, cwd=None, env=None):
    """Run ``git <arguments>`` and return its standard output; fail the test when git fails."""
    result = subprocess.run(["git", *map(str, arguments)], cwd=cwd, env=env or GIT_ENV, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"git {arguments} failed: {result.stderr}")
    return result.stdout.strip()


class RepositoryCase(unittest.TestCase):
    """A temporary folder with `source`, a repository with one commit and one tag."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.source = self.folder / "source"
        git("init", "--quiet", "--initial-branch", "trunk", self.source)
        self.commit("first")
        git("tag", "v1", cwd=self.source)
        self.url = self.source.as_uri()
        self.root = self.folder / "mirrors"
        self.github_env = self.folder / "github-env"

    def commit(self, text):
        """Add one commit to `source` and return its id."""
        (self.source / "file").write_text(text)
        git("add", "file", cwd=self.source)
        git("commit", "--quiet", "--message", text, cwd=self.source)
        return git("rev-parse", "HEAD", cwd=self.source)

    def prepare(self, work_root=None):
        """Make or refresh the copy of `source`."""
        return deps.prepare(self.url, self.root, work_root, GIT_ENV)

    def exported(self, environ=GIT_ENV):
        """Return ``environ`` with the variables that ``export`` wrote for the copy of `source`."""
        self.github_env.write_text("")
        mirror = deps.mirror_path(self.root, self.url)
        deps.export({self.url: mirror}, environ, self.github_env)
        return {**environ, **dict(line.split("=", 1) for line in self.github_env.read_text().splitlines())}


class NameTests(unittest.TestCase):
    def test_both_spellings_of_a_url_have_one_copy(self):
        with_suffix = deps.mirror_path("/m", "https://github.com/ggml-org/llama.cpp.git")
        self.assertEqual(with_suffix, pathlib.Path("/m/github.com/ggml-org/llama.cpp.git"))
        self.assertEqual(with_suffix, deps.mirror_path("/m", "https://github.com/ggml-org/llama.cpp"))


class MirrorTests(RepositoryCase):
    def test_the_first_call_clones_the_branches_and_the_tags(self):
        mirror = self.prepare()
        self.assertEqual(git("--git-dir", mirror, "rev-parse", "trunk"), git("rev-parse", "HEAD", cwd=self.source))
        self.assertEqual(git("--git-dir", mirror, "tag"), "v1")
        self.assertEqual(git("--git-dir", mirror, "symbolic-ref", "HEAD"), "refs/heads/trunk")
        self.assertEqual(list(mirror.parent.glob("*.partial-*")), [])

    def test_a_later_call_fetches_what_is_new(self):
        mirror = self.prepare()
        newest = self.commit("second")
        mirror.with_name(mirror.name + ".refreshed").unlink()
        self.prepare()
        self.assertEqual(git("--git-dir", mirror, "rev-parse", "trunk"), newest)

    def test_a_call_a_short_time_after_a_fetch_does_not_fetch(self):
        mirror = self.prepare()
        first = git("--git-dir", mirror, "rev-parse", "trunk")
        self.commit("second")
        self.prepare()
        self.assertEqual(git("--git-dir", mirror, "rev-parse", "trunk"), first)

    def test_a_failed_fetch_keeps_the_copy(self):
        mirror = self.prepare()
        mirror.with_name(mirror.name + ".refreshed").unlink()
        self.source.rename(self.folder / "gone")
        self.assertEqual(self.prepare(), mirror)
        self.assertEqual(git("--git-dir", mirror, "tag"), "v1")

    def test_a_copy_that_cannot_be_made_is_not_used(self):
        self.source.rename(self.folder / "gone")
        self.assertIsNone(self.prepare())
        self.assertFalse(deps.mirror_path(self.root, self.url).exists())

    def test_a_clone_in_a_build_tree_is_the_seed_of_the_copy(self):
        # The layout of a runner: <work>/<repository>/<repository>/.build/checkouts/<dependency>.
        work = self.folder / "work"
        checkout = work / "Package" / "Package" / ".build" / "checkouts" / "dependency"
        git("init", "--quiet", checkout)
        git("-c", "protocol.file.allow=always", "submodule", "add", "--quiet", self.url, "sub", cwd=checkout)
        seed_only = git("commit", "--quiet", "--allow-empty", "--message", "only in the seed", cwd=checkout / "sub")
        self.assertEqual(seed_only, "")
        seed_commit = git("rev-parse", "HEAD", cwd=checkout / "sub")
        mirror = self.prepare(work_root=work)
        # The object that only the seed has shows where the copy came from.
        self.assertEqual(git("--git-dir", mirror, "cat-file", "-t", seed_commit), "commit")
        self.assertEqual(git("--git-dir", mirror, "rev-parse", "trunk"), git("rev-parse", "HEAD", cwd=self.source))
        self.assertEqual(git("--git-dir", mirror, "symbolic-ref", "HEAD"), "refs/heads/trunk")

    def test_two_jobs_at_one_moment_make_one_whole_copy(self):
        env = {**GIT_ENV, "GIT_MIRROR_ROOT": str(self.root)}
        command = [sys.executable, "-I", str(SCRIPT), "mirror", self.url]
        jobs = [subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) for _ in range(4)]
        outputs = [job.communicate()[0] for job in jobs]
        self.assertEqual([job.returncode for job in jobs], [0, 0, 0, 0])
        self.assertEqual(sum("cloned from the network" in output for output in outputs), 1, outputs)
        mirror = deps.mirror_path(self.root, self.url)
        git("--git-dir", mirror, "fsck", "--no-dangling")
        self.assertEqual(list(mirror.parent.glob("*.partial-*")), [])


class ExportTests(RepositoryCase):
    def test_a_submodule_with_either_spelling_of_the_url_clones_from_the_copy(self):
        # The URL answers nowhere, so only the copy can give the submodule.
        self.url = "https://example.invalid/org/big.git"
        mirror = deps.mirror_path(self.root, self.url)
        mirror.parent.mkdir(parents=True)
        git("clone", "--quiet", "--bare", self.source, mirror)
        env = self.exported()
        for name, url in (("with-suffix", self.url), ("no-suffix", self.url[: -len(".git")])):
            parent = self.folder / name
            git("init", "--quiet", parent)
            git("submodule", "add", "--quiet", url, "sub", cwd=parent, env=env)
            git("commit", "--quiet", "--message", "submodule", cwd=parent)
            clone = self.folder / (name + "-clone")
            git("clone", "--quiet", parent, clone)
            git("submodule", "update", "--init", "--recursive", cwd=clone, env=env)
            self.assertEqual((clone / "sub" / "file").read_text(), "first")
            # The clone still names the network URL, so it stays correct with no copy.
            self.assertEqual(git("config", "remote.origin.url", cwd=clone / "sub"), url)

    def test_the_pairs_of_the_workflow_stay_and_a_second_call_adds_nothing(self):
        workflow = {**GIT_ENV, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "maintenance.autoDetach", "GIT_CONFIG_VALUE_0": "false"}
        once = self.exported(workflow)
        twice = self.exported(once)
        self.assertEqual(deps.config_pairs(once), deps.config_pairs(twice))
        self.assertEqual(deps.config_pairs(once)[0], ("maintenance.autoDetach", "false"))
        self.assertEqual(once["GIT_CONFIG_COUNT"], "3")

    def test_the_fetch_into_a_copy_reads_the_network_and_not_the_copy(self):
        self.assertEqual(deps.config_pairs(deps.without_config(self.exported())), [])


class BoundedTests(unittest.TestCase):
    def test_a_command_in_time_gives_its_exit_status(self):
        self.assertEqual(deps.run_bounded(["sh", "-c", "exit 7"], 30), 7)

    def test_the_limit_ends_the_whole_process_group(self):
        with tempfile.TemporaryDirectory() as folder:
            pid_file = pathlib.Path(folder) / "pid"
            started = time.monotonic()
            status = deps.run_bounded(["sh", "-c", f"sleep 300 & echo $! > {pid_file}; wait"], 1)
            self.assertEqual(status, deps.TIMED_OUT)
            self.assertLess(time.monotonic() - started, 30)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)


class ResolveTests(unittest.TestCase):
    """`resolve` with a `swift` that the test writes, which counts its calls in `calls`."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.package = self.folder / "package"
        (self.package / ".build" / "checkouts" / "half-a-clone").mkdir(parents=True)
        (self.package / ".build" / "workspace-state.json").write_text("{}")
        (self.package / ".build" / "debug").mkdir()

    def resolve(self, swift_body, attempt_minutes="0.05"):
        """Run `resolve` with ``swift_body`` as the shell text of `swift`; return (status, calls)."""
        swift = self.folder / "bin" / "swift"
        swift.parent.mkdir(exist_ok=True)
        calls = self.folder / "calls"
        swift.write_text(f"#!/bin/sh\necho call >> {calls}\ncount=$(wc -l < {calls})\n{swift_body}\n")
        swift.chmod(0o755)
        env = {**GIT_ENV, "PATH": f"{swift.parent}:{GIT_ENV['PATH']}"}
        command = [sys.executable, "-I", str(SCRIPT), "resolve", "--package-path", str(self.package), "--attempt-minutes", attempt_minutes]
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        return result.returncode, len(calls.read_text().splitlines())

    def test_a_first_attempt_that_passes_is_the_only_one(self):
        self.assertEqual(self.resolve("exit 0"), (0, 1))
        self.assertTrue((self.package / ".build" / "checkouts" / "half-a-clone").is_dir())

    def test_a_failed_attempt_is_tried_again_from_no_dependency_state(self):
        self.assertEqual(self.resolve('[ "$count" -gt 1 ]'), (0, 2))
        self.assertFalse((self.package / ".build" / "checkouts").exists())
        self.assertFalse((self.package / ".build" / "workspace-state.json").exists())
        self.assertTrue((self.package / ".build" / "debug").is_dir())

    def test_an_attempt_that_reaches_the_limit_is_tried_again(self):
        self.assertEqual(self.resolve('[ "$count" -gt 1 ] || sleep 300'), (0, 2))

    def test_two_failed_attempts_fail(self):
        self.assertEqual(self.resolve("exit 1"), (1, 2))


if __name__ == "__main__":
    unittest.main()
