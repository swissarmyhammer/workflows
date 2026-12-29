#!/usr/bin/env python3
"""Tests of the limit of bin/sah-build (SAH_BUILD_TIMEOUT) and of its line.

Run: python3 -I tests/sah-build/test_sah_build_limit.py

Each test has its own lock path (SAH_BUILD_LOCKS), so it takes no turn from a real build.
"""

import os
import pathlib
import subprocess
import tempfile
import time
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "bin" / "sah-build"


class LimitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.locks = str(self.folder / "slot")

    def start(self, *command, limit=None, processors=0):
        env = {k: v for k, v in os.environ.items() if k != "SAH_BUILD_TIMEOUT"}
        env["SAH_BUILD_LOCKS"] = self.locks
        env["SAH_BUILD_PROCESSORS"] = str(processors)
        if limit is not None:
            env["SAH_BUILD_TIMEOUT"] = limit
        return subprocess.Popen([SCRIPT, *command], env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def run_build(self, *command, limit=None, given=""):
        process = self.start(*command, limit=limit)
        out, err = process.communicate(given, timeout=60)
        return process.returncode, out, err

    def alive(self, name):
        pid = int((self.folder / name).read_text())
        return subprocess.run(["/bin/kill", "-0", str(pid)], capture_output=True).returncode == 0

    def hold(self):
        """Another run that works until the test closes its input."""
        holder = subprocess.Popen(["/usr/bin/lockf", "-s", "-t", "0", f"{self.locks}.run.0", "/bin/sh", "-c", "echo; cat"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        holder.stdout.readline()
        self.addCleanup(holder.communicate)
        return holder

    def set_last_start(self, seconds_ago):
        path = pathlib.Path(self.locks + ".started")
        path.touch()
        os.utime(path, (time.time() - seconds_ago,) * 2)

    def assert_waits(self, reason, *command, **options):
        """Starts a run, and reads that it waits, and why."""
        process = self.start(*command, **options)
        self.assertRegex(process.stderr.readline(), "this run waits: " + reason)
        return process

    def test_a_second_run_works_beside_the_first_when_the_mac_has_room(self):
        self.set_last_start(3600)
        holder = self.hold()
        process = self.start("/usr/bin/true", processors=100_000)
        process.communicate(timeout=60)
        self.assertEqual((process.returncode, holder.poll()), (0, None))

    def test_a_second_run_waits_while_the_load_is_high(self):
        self.set_last_start(3600)
        holder = self.hold()
        process = self.assert_waits("the load is .* on 0 processors", "/usr/bin/true")
        holder.communicate()
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0)

    def test_a_second_run_waits_until_the_load_shows_the_run_before_it(self):
        self.set_last_start(0)
        holder = self.hold()
        process = self.assert_waits("the load does not show the last run yet", "/usr/bin/true", processors=100_000)
        holder.communicate()
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0)

    def test_the_runs_start_in_the_order_of_their_arrival(self):
        self.set_last_start(3600)
        holder = self.hold()
        log = self.folder / "order"
        reasons = {"a": "the load", "b": "1 older", "c": "2 older"}
        runs = [self.assert_waits(reason, "/bin/sh", "-c", f"echo {name} >> {log}") for name, reason in reasons.items()]
        holder.communicate()
        for run in runs:
            run.communicate(timeout=60)
        self.assertEqual(log.read_text().split(), ["a", "b", "c"])

    def test_a_run_with_no_limit_keeps_its_output_and_its_status(self):
        code, out, err = self.run_build("/bin/sh", "-c", "cat; exit 7", given="words")
        self.assertEqual((code, out), (7, "words"))
        self.assertIn("this run has its slot", err)
        self.assertNotIn("LIMIT", err)

    def test_a_run_that_ends_before_its_limit_keeps_its_output_and_its_status(self):
        for status in (0, 7, 75, 124):
            begin = time.monotonic()
            code, out, err = self.run_build("/bin/sh", "-c", f"cat; exit {status}", limit="50", given="words")
            self.assertEqual((code, out), (status, "words"))
            self.assertNotIn("LIMIT", err)
            self.assertLess(time.monotonic() - begin, 30, "the watcher of the limit kept the run open")

    def test_the_limit_ends_the_command_and_a_child_with_its_own_process_group(self):
        script = ("import os, subprocess, sys, time\n"
                  "child = subprocess.Popen(['/bin/sleep', '300'], start_new_session=True)\n"
                  "open(sys.argv[1] + '/child', 'w').write(str(child.pid))\n"
                  "open(sys.argv[1] + '/command', 'w').write(str(os.getpid()))\n"
                  "time.sleep(300)\n")
        code, _, err = self.run_build("/usr/bin/python3", "-c", script, str(self.folder), limit="5")
        self.assertEqual(code, 124)
        self.assertIn("LIMIT: the run worked for 5 s", err)
        self.assertFalse(self.alive("command"))
        self.assertFalse(self.alive("child"))

    def test_the_limit_ends_a_command_that_ignores_the_first_signal(self):
        code, _, _ = self.run_build("/bin/sh", "-c", f"trap '' TERM; echo $$ > {self.folder}/command; while true; do sleep 1; done",
                                    limit="2")
        self.assertEqual(code, 124)
        self.assertFalse(self.alive("command"))

    def test_the_limit_starts_after_the_wait(self):
        holder = self.hold()
        process = self.assert_waits("", "/bin/echo", "done", limit="50")
        self.assertIsNone(process.poll())
        holder.communicate()
        out, err = process.communicate(timeout=60)
        self.assertEqual((process.returncode, out), (0, "done\n"))
        self.assertIn("its limit of 50 s starts now", err)

    def test_the_next_run_starts_after_the_limit(self):
        self.assertEqual(self.run_build("/bin/sleep", "300", limit="1")[0], 124)
        self.assertEqual(self.run_build("/usr/bin/true")[0], 0)
        self.assertEqual(list(self.folder.glob("slot.queue.*")) + list(self.folder.glob("slot.run.*")), [])

    def test_a_limit_that_is_no_number_is_refused(self):
        code, _, err = self.run_build("/usr/bin/true", limit="50m")
        self.assertEqual(code, 64)
        self.assertIn("SAH_BUILD_TIMEOUT", err)


if __name__ == "__main__":
    unittest.main()
