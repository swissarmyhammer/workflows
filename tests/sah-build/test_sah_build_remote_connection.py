#!/usr/bin/env python3
"""Tests of bin/sah-build-remote when its SSH connection fails, and of its choice of the Mac.

Run: python3 -I tests/sah-build/test_sah_build_remote_connection.py

Each test uses a copy of the script that calls a stub in place of ssh and rsync, so it needs no remote Mac and no slot.
The stub writes one line for each call: the step (ask, copy, check or run) and the Mac.
"""

import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
BIN = ROOT / "bin"
# The check of the test results, which the script sends to the remote Mac.
CHECK = pathlib.Path(".github", "actions", "swift-test", "check_swift_test_summaries.py")
# The steps of a run, in their order.
STEPS = ("ask", "copy", "tool", "check", "run")

STUB = r"""#!/bin/sh
# A run also writes the path that it gives to the command for the check of the test results.
# FAIL_<step>=<number>: so many calls of the step end with status 255, as from a connection that fails.
all="$*"
case "$all" in
  *run-logged*) step=run ;;
  *"df -g"*) step=ask ;;
  *--delete*) step=copy ;;
  *check_swift_test_summaries.py*) step=tool ;;
  *" true") step=check ;;
  *) step=other ;;
esac
host=$(echo "$all" | /usr/bin/grep -oE '(runner@)?(m3u1|mini-01|m5u[12])\.local' | /usr/bin/head -1)
echo "$step $host" >> "$STUB_FOLDER/calls"
if [ "$step" = ask ]; then echo "$all" > "$STUB_FOLDER/ask"; fi
count=$(/usr/bin/grep -c "^$step " "$STUB_FOLDER/calls")
eval "fail=\${FAIL_$step:-0}; status=\${STATUS_$step:-0}"
if [ "$count" -le "$fail" ]; then echo "Connection timed out during banner exchange" >&2; exit 255; fi
if [ "$step" = run ]; then cat; echo "$all" | /usr/bin/grep -oE 'SAH_SWIFT_TEST_CHECK=[^ ]*' > "$STUB_FOLDER/check"; fi
if [ "$step" = copy ]; then echo "$all" > "$STUB_FOLDER/copy"; fi
if [ "$step" = tool ]; then echo "$all" > "$STUB_FOLDER/tool"; fi
if [ "$step" = run ] && [ "$count" -le "${NO_SLOT_run:-0}" ]; then exit 79; fi
exit "$status"
"""


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.source = self.folder / "Package"
        self.source.mkdir()
        stub = self.folder / "stub"
        stub.write_text(STUB)
        stub.chmod(0o755)
        text = (BIN / "sah-build-remote").read_text()
        self.stub = stub
        for old, new in (("/usr/bin/ssh", str(stub)), ("/usr/bin/rsync", str(stub)), ("sshpause=5", "sshpause=0")):
            self.assertIn(old, text)
            text = text.replace(old, new)
        workflows = self.folder / "workflows"
        (workflows / "bin").mkdir(parents=True)
        self.script = workflows / "bin" / "sah-build-remote"
        self.script.write_text(text)
        self.script.chmod(0o755)
        for name in ("sah-build", "sah-build-limit"):
            (workflows / "bin" / name).write_text((BIN / name).read_text())
        self.check = workflows / CHECK
        self.check.parent.mkdir(parents=True)
        self.check.write_text((ROOT / CHECK).read_text())

    def run_remote(self, host="m5u1.local", given="", script=None, **plan):
        env = {k: v for k, v in os.environ.items() if not k.startswith("SAH_")}
        env["STUB_FOLDER"] = str(self.folder)
        if host:
            env["SAH_REMOTE_HOST"] = host
        env.update({k: str(v) for k, v in plan.items()})
        done = subprocess.run([script or self.script, "swift", "--version"], cwd=self.source, env=env, input=given,
                              capture_output=True, text=True, timeout=60)
        calls = self.folder / "calls"
        self.calls = calls.read_text().splitlines() if calls.exists() else []
        return done.returncode, done.stdout, done.stderr

    def count(self, step):
        return sum(call.startswith(step + " ") for call in self.calls)

    def counts(self):
        return [self.count(step) for step in STEPS]

    def test_a_good_connection_needs_one_try_for_each_step(self):
        code, out, err = self.run_remote(given="words")
        self.assertEqual((code, out, err), (0, "words", ""))
        self.assertEqual(self.counts(), [1, 1, 1, 1, 1])

    def test_the_command_gets_the_path_of_the_check_that_was_sent(self):
        """A test script of a package has no checkout of the workflows repository there."""
        self.run_remote()
        source, target = (self.folder / "tool").read_text().split()[-2:]
        self.assertEqual(source, str(self.check.resolve()))
        host, folder = target.split(":")
        self.assertEqual(host, "m5u1.local")
        given = (self.folder / "check").read_text().strip()
        self.assertEqual(given, f"SAH_SWIFT_TEST_CHECK=$HOME/{folder}{self.check.name}")

    def test_each_copy_goes_through_the_one_connection(self):
        """A copy with no options of its own would ask for a new connection, which can fail."""
        self.run_remote()
        for step in ("copy", "tool"):
            with self.subTest(step=step):
                copy = (self.folder / step).read_text()
                self.assertTrue(copy.startswith(f"-a -e {self.stub} -o BatchMode=yes "), copy)
                self.assertIn("-o ControlPath=", copy)

    def test_a_link_to_the_script_finds_the_check(self):
        """The folder of the link has no check beside it."""
        link = self.folder / "link"
        link.symlink_to(self.script)
        code, _, err = self.run_remote(script=link)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.count("tool"), 1)

    def test_a_check_that_cannot_be_copied_is_named(self):
        """The command does not start: its test script would have no check."""
        code, _, err = self.run_remote(STATUS_tool=23)
        self.assertEqual((code, self.counts()), (74, [1, 1, 1, 0, 0]))
        self.assertIn("the copy of check_swift_test_summaries.py to m5u1.local failed", err)

    def test_a_script_with_no_check_stops_before_any_connection(self):
        """A copy of the script outside its repository would give a run with no check."""
        self.check.unlink()
        code, _, err = self.run_remote()
        self.assertEqual((code, self.calls), (70, []))
        self.assertIn("check_swift_test_summaries.py is missing", err)

    def test_a_connection_that_fails_two_times_is_tried_again(self):
        for number, step in enumerate(STEPS[:-1]):
            with self.subTest(step=step):
                (self.folder / "calls").unlink(missing_ok=True)
                code, _, err = self.run_remote(**{f"FAIL_{step}": 2})
                self.assertEqual(code, 0)
                expected = [1, 1, 1, 1, 1]
                expected[number] = 3
                self.assertEqual(self.counts(), expected)
                self.assertIn("the SSH connection to m5u1.local failed (try 2 of 4)", err)

    def test_a_connection_that_always_fails_ends_after_the_limit(self):
        for number, (step, status) in enumerate((("ask", 75), ("copy", 74), ("tool", 74), ("check", 75))):
            with self.subTest(step=step):
                (self.folder / "calls").unlink(missing_ok=True)
                code, _, err = self.run_remote(**{f"FAIL_{step}": 99})
                self.assertEqual(code, status)
                self.assertEqual(self.counts(), [1] * number + [4] + [0] * (len(STEPS) - 1 - number))
                self.assertIn("the SSH connection to m5u1.local failed 4 times", err)

    def test_the_command_runs_only_one_time(self):
        for status in (1, 124, 255):
            with self.subTest(status=status):
                (self.folder / "calls").unlink(missing_ok=True)
                code, _, _ = self.run_remote(STATUS_run=status)
                self.assertEqual(code, status)
                self.assertEqual(self.counts(), [1, 1, 1, 1, 1])

    def test_a_copy_that_fails_for_a_different_reason_is_not_tried_again(self):
        code, _, _ = self.run_remote(STATUS_copy=23)
        self.assertEqual(code, 74)
        self.assertEqual(self.counts(), [1, 1, 0, 0, 0])

    def test_a_refusal_of_the_mac_is_not_tried_again(self):
        code, _, err = self.run_remote(STATUS_ask=73)
        self.assertEqual(code, 73)
        self.assertIn("LOW DISK", err)
        self.assertEqual(self.counts(), [1, 0, 0, 0, 0])

    def test_each_mac_has_its_disk_line(self):
        for host, line, new_line in (("m3u1", 10, 15), ("m5u1", 10, 15), ("m5u2", 45, 50)):
            with self.subTest(host=host):
                _, _, err = self.run_remote(host=host, STATUS_ask=73)
                self.assertIn(f"(below {new_line} GiB: no new folder there; below {line} GiB: no run there)", err)
                ask = (self.folder / "ask").read_text()
                self.assertIn(f"n={line}; ", ask)
                self.assertIn(f"|| n={new_line}; ", ask)
                self.assertIn(f"[ $f -ge {line} ] || exit 73", ask)
                self.assertIn(f"[ $f -ge {new_line} ] || exit 73", ask)

    def test_each_mac_has_its_account(self):
        macs = {None: "runner@m3u1.local", "m3u1": "runner@m3u1.local", "M3U1.local.": "runner@m3u1.local",
                "runner@m3u1.local": "runner@m3u1.local", "m5u1": "m5u1.local", "m5u1.local": "m5u1.local",
                "m5u2": "m5u2.local", "M5U2.local": "m5u2.local"}
        for named, used in macs.items():
            for kind in ({}, {"SAH_REMOTE_WINDOW": 1}, {"SAH_REMOTE_EXCLUSIVE": 1}):
                with self.subTest(named=named, kind=kind):
                    (self.folder / "calls").unlink(missing_ok=True)
                    code, _, _ = self.run_remote(host=named, **kind)
                    self.assertEqual(code, 0)
                    self.assertEqual(self.calls, [f"{step} {used}" for step in STEPS])

    def test_the_ci_mac_is_refused_before_any_connection(self):
        for host in ("runner@mini-01.local", "mini-01", "MINI-01.local.", "wballard@mini-01"):
            for kind in ({}, {"SAH_REMOTE_WINDOW": 1}, {"SAH_REMOTE_EXCLUSIVE": 1}):
                with self.subTest(host=host, kind=kind):
                    code, _, err = self.run_remote(host=host, **kind)
                    self.assertEqual((code, self.calls), (73, []))
                    self.assertIn("mini-01 is for CI only", err)

    def test_a_ci_mac_with_an_unknown_name_is_refused_by_the_remote_test(self):
        code, _, err = self.run_remote(host="10.0.0.1", STATUS_ask=69)
        self.assertEqual((code, self.counts()), (73, [1, 0, 0, 0, 0]))
        self.assertIn("mini-01 is for CI only", err)

    def test_a_window_run_asks_again_when_no_slot_is_free(self):
        code, _, err = self.run_remote(SAH_REMOTE_WINDOW=1, NO_SLOT_run=2)
        self.assertEqual(code, 0)
        self.assertEqual(self.counts(), [3, 3, 3, 3, 3])
        self.assertIn("it asks again (round 1)", err)

    def test_a_normal_run_does_not_start_beside_a_window_run(self):
        code, _, err = self.run_remote(host=None, STATUS_ask=72)
        self.assertEqual((code, self.counts()), (73, [1, 0, 0, 0, 0]))
        self.assertIn("a window run works or waits on runner@m3u1.local", err)


if __name__ == "__main__":
    unittest.main()
