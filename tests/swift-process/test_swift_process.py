#!/usr/bin/env python3
"""Tests of .github/actions/swift-process/swift_process.py.

Run: python3 -I tests/swift-process/test_swift_process.py

Each test starts real processes: `sleep`, and bash scripts that stand for `swift test` and for
the processes below it. `exec -a NAME` gives a process the name of a SwiftPM executable. No
test starts Swift.
"""

import importlib.util
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE.parent.parent / ".github" / "actions" / "swift-process" / "swift_process.py"

# Write no __pycache__ beside the script, in this repository or in a runner's copy of the action.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("swift_process", SCRIPT)
swift_process = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swift_process)

# 0.02 minutes: the limit of a command that a test lets reach its limit.
SHORT_LIMIT_MINUTES = "0.02"
# How long a test waits for something that must happen, before it fails.
PATIENCE_SECONDS = 30
# A process that ignores SIGTERM, as a hung `swift test` can. A process that it starts ignores it too.
IGNORE_TERM = 'trap "" TERM; '


def exists(pid):
    """Return True when a process with ``pid`` exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until(condition, seconds=PATIENCE_SECONDS):
    """Return True as soon as ``condition()`` is true, or False after ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


class ProcessCase(unittest.TestCase):
    """A temporary folder, and the end of every process that a test recorded."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name).resolve()
        self.started = []
        self.addCleanup(self.end_started)

    def end_started(self):
        """End each process that the test recorded and the code under test left alive."""
        for pid in self.started:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def pid_file(self, name):
        """Return the path of a file that a script of the test writes a process id into."""
        return self.folder / name

    def pid_in(self, path):
        """Wait for the process id in the file ``path``, record it, and return it."""
        self.assertTrue(wait_until(lambda: path.exists() and path.read_text().strip()), f"{path} was not written")
        pid = int(path.read_text())
        self.started.append(pid)
        return pid

    def wrapper(self, script, *options):
        """Start `swift_process.py run` with the bash text ``script`` as the command; return the Popen."""
        command = [sys.executable, "-I", str(SCRIPT), "run", *options, "--", "bash", "-c", script]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def assert_ended(self, *pids):
        """Fail when one of ``pids`` is still a process."""
        for pid in pids:
            self.assertTrue(wait_until(lambda: not exists(pid), 2), f"process {pid} is still alive")


class RunTests(ProcessCase):
    """`run`: the command, its limit, and what stays when it ends."""

    def child_script(self, prefix=""):
        """Return (bash text, pid file): a command that starts a child and waits for it."""
        path = self.pid_file("child")
        return f"{prefix}sleep 300 & echo $! > {path}; wait", path

    def test_a_command_in_time_gives_its_exit_status_and_its_output(self):
        log = self.folder / "log"
        process = self.wrapper("echo out; echo err >&2; exit 7", "--tee", str(log))
        output, _ = process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, 7)
        self.assertEqual(sorted(output.split()), ["err", "out"])
        self.assertEqual(sorted(log.read_text().split()), ["err", "out"])

    def test_the_limit_ends_the_whole_process_group(self):
        script, path = self.child_script()
        process = self.wrapper(script, "--limit-minutes", SHORT_LIMIT_MINUTES)
        child = self.pid_in(path)
        _, errors = process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, swift_process.TIMED_OUT)
        self.assertIn("reached its limit", errors)
        self.assert_ended(child)

    def test_a_child_that_ignores_term_is_killed_at_the_limit(self):
        script, path = self.child_script(IGNORE_TERM)
        started = time.monotonic()
        process = self.wrapper(script, "--limit-minutes", SHORT_LIMIT_MINUTES)
        child = self.pid_in(path)
        process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, swift_process.TIMED_OUT)
        # Only SIGKILL ends this child, and SIGKILL comes after the grace time.
        self.assertGreaterEqual(time.monotonic() - started, swift_process.TERMINATE_GRACE_SECONDS)
        self.assert_ended(child)

    def test_a_child_that_the_command_leaves_running_is_ended(self):
        path = self.pid_file("child")
        process = self.wrapper(f"sleep 300 & echo $! > {path}; exit 3")
        process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, 3)
        self.assert_ended(self.pid_in(path))

    def test_a_cancelled_wrapper_leaves_no_child_behind(self):
        script, path = self.child_script()
        process = self.wrapper(script)
        child = self.pid_in(path)
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, 128 + signal.SIGTERM)
        self.assert_ended(child)

    def test_the_two_signals_of_the_runner_end_a_child_that_ignores_term(self):
        # GitHub's runner sends SIGINT, then SIGTERM some seconds later. The second signal
        # arrives in the grace time of the first, and must not stop the SIGKILL that follows.
        script, path = self.child_script(IGNORE_TERM)
        process = self.wrapper(script)
        child = self.pid_in(path)
        process.send_signal(signal.SIGINT)
        time.sleep(1)
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=PATIENCE_SECONDS)
        # The second signal waited for the end of the child, and is then the exit status.
        self.assertEqual(process.returncode, 128 + signal.SIGTERM)
        self.assert_ended(child)

    def test_a_command_that_is_taken_as_hung_is_ended(self):
        script, path = self.child_script()
        process = self.wrapper(script, "--sample-after-minutes", SHORT_LIMIT_MINUTES, "--sample-folder", str(self.folder / "samples"))
        child = self.pid_in(path)
        _, errors = process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, swift_process.TIMED_OUT)
        # No process of the command has the name of a test process, so the log lists them all.
        self.assertIn(f"pid {child}, age", errors)
        self.assertIn("sampled and ended its processes", errors)
        self.assert_ended(child)

    def session_script(self, then):
        """Return (bash text, pid file): a command that starts a process in a session of its own, then runs ``then``."""
        path = self.pid_file("escaped")
        escape = f"import os, time; os.setsid(); open({str(path)!r}, 'w').write(str(os.getpid())); time.sleep(300)"
        return f'{sys.executable} -I -c "{escape}" & {then}', path

    def test_a_process_in_a_session_of_its_own_is_ended_at_the_limit(self):
        script, path = self.session_script("wait")
        process = self.wrapper(script, "--limit-minutes", SHORT_LIMIT_MINUTES)
        escaped = self.pid_in(path)
        process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, swift_process.TIMED_OUT)
        self.assertNotEqual(os.getpgid(os.getpid()), escaped)
        self.assert_ended(escaped)

    def test_a_process_in_a_session_of_its_own_that_lost_its_parent_is_ended(self):
        # The command ends after the wrapper recorded the process. The process then has pid 1
        # as its parent and is in no group of the command: only the record finds it.
        script, path = self.session_script(f"sleep {swift_process.TICK_SECONDS * 3}")
        process = self.wrapper(script)
        escaped = self.pid_in(path)
        process.communicate(timeout=PATIENCE_SECONDS)
        self.assertEqual(process.returncode, 0)
        self.assert_ended(escaped)

    def test_a_wrapper_whose_parent_was_killed_ends_the_command(self):
        # What a step sees when its shell gets SIGKILL: no signal reaches the wrapper.
        script, path = self.child_script()
        wrapper = [sys.executable, "-I", str(SCRIPT), "run", "--", "bash", "-c", script]
        shell = subprocess.Popen(["bash", "-c", '"$@" & wait', "bash", *wrapper], stderr=subprocess.DEVNULL)
        child = self.pid_in(path)
        shell.kill()
        shell.wait()
        self.assertTrue(wait_until(lambda: not exists(child)), f"process {child} is still alive")


class SweepTests(ProcessCase):
    """`sweep`: the processes that an earlier job left, and the ones that it must not touch."""

    def setUp(self):
        super().setUp()
        self.workspace = self.folder / "work" / "App" / "App"
        self.workspace.mkdir(parents=True)

    def orphan(self, name, folder, command="sleep 300", prefix=""):
        """Start ``command`` with the process name ``name`` in ``folder``, with pid 1 as its parent; return its pid.

        That is a process of an earlier job: the shell that started it has ended.
        """
        path = self.pid_file(f"orphan-{len(self.started)}")
        script = f'cd "$1"; {prefix}(exec -a {name} {command}) & echo $! > "$2"'
        subprocess.run(["bash", "-c", script, "bash", str(folder), str(path)], check=True, stdout=subprocess.DEVNULL)
        pid = self.pid_in(path)
        self.assertTrue(wait_until(lambda: swift_process.processes()[pid].ppid == 1))
        return pid

    def sweep(self):
        """Run `sweep` on the workspace of the test; return what it printed."""
        command = [sys.executable, "-I", str(SCRIPT), "sweep", "--workspace", str(self.workspace)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=PATIENCE_SECONDS * 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stderr

    def test_a_stale_process_in_the_workspace_is_ended_and_one_outside_is_left_alone(self):
        package = self.workspace / "IntegrationTests"
        package.mkdir()
        other = self.folder / "work" / "Other" / "Other"
        other.mkdir(parents=True)
        stale = self.orphan("swift-test", package)
        outside = self.orphan("swift-test", other)
        printed = self.sweep()
        self.assert_ended(stale)
        self.assertTrue(exists(outside))
        self.assertIn(f"pid {stale}, age", printed)
        self.assertNotIn(f"pid {outside}", printed)

    def test_a_stale_process_that_names_the_workspace_in_its_arguments_is_ended(self):
        # `swiftpm-testing-helper` gets the test bundle as a path, whatever its working directory is.
        bundle = self.workspace / ".build" / "debug" / "AppPackageTests.xctest"
        loop = f"bash -c 'while :; do sleep 1; done' helper --test-bundle-path {bundle}"
        stale = self.orphan("swiftpm-testing-helper", self.folder, command=loop)
        self.sweep()
        self.assert_ended(stale)

    def test_a_stale_process_that_ignores_term_is_killed(self):
        stale = self.orphan("swift-build", self.workspace, prefix=IGNORE_TERM)
        printed = self.sweep()
        self.assert_ended(stale)
        self.assertIn(f"ending pid {stale} with SIGKILL", printed)

    def test_a_workspace_with_a_longer_name_is_another_workspace(self):
        longer = self.workspace.with_name("App-2")
        longer.mkdir()
        by_folder = self.orphan("swift-test", longer)
        loop = f"bash -c 'while :; do sleep 1; done' helper --package-path {longer}"
        by_argument = self.orphan("swift-package", self.folder, command=loop)
        self.sweep()
        self.assertTrue(exists(by_folder))
        self.assertTrue(exists(by_argument))

    def test_a_process_with_another_name_is_left_alone(self):
        other = self.orphan("swift-frontend", self.workspace)
        self.sweep()
        self.assertTrue(exists(other))

    def test_a_process_of_this_job_is_left_alone(self):
        # This process is below the process that runs the sweep's parent: the current job.
        path = self.pid_file("ours")
        ours = subprocess.Popen(["bash", "-c", f"echo $$ > {path}; exec -a swift-build sleep 300"], cwd=self.workspace)
        self.addCleanup(ours.wait)
        self.addCleanup(ours.kill)
        self.pid_in(path)
        self.sweep()
        self.assertIsNone(ours.poll())


if __name__ == "__main__":
    unittest.main()
