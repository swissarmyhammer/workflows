#!/usr/bin/env python3
"""Tests of .github/actions/ui-session-check/check_ui_session.sh.

Run: python3 -I tests/ui-session-check/test_check_ui_session.py

Each test runs the script with `whoami`, `stat`, `ioreg` and `pmset` replaced by programs in a
folder at the front of PATH: the runner user is `runner`, it owns the console, and `ioreg` prints
a sample `ioreg -n Root -d1 -a` plist with the key names of macOS.
"""

import os
import pathlib
import plistlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
CHECK = HERE.parent.parent / ".github" / "actions" / "ui-session-check" / "check_ui_session.sh"


def session(user, session_id, on_console, locked):
    """Return one entry of IOConsoleUsers. ioreg leaves CGSSessionScreenIsLocked out when the
    screen is not locked."""
    entry = {
        "kCGSSessionUserNameKey": user,
        "kCGSSessionIDKey": session_id,
        "kCGSSessionOnConsoleKey": on_console,
        "kCGSessionLoginDoneKey": True,
    }
    if locked:
        entry["CGSSessionScreenIsLocked"] = True
    return entry


def run_check(sessions):
    """Run the check with `sessions` in IOConsoleUsers; return the exit status and the output."""
    with tempfile.TemporaryDirectory() as folder:
        stubs = pathlib.Path(folder)
        plist = stubs / "ioreg.plist"
        plist.write_bytes(plistlib.dumps({"IOConsoleUsers": sessions}))
        programs = {
            "whoami": "echo runner",
            "stat": "echo runner",
            "ioreg": f"cat '{plist}'",
            "pmset": "true",
        }
        for name, body in programs.items():
            program = stubs / name
            program.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            program.chmod(0o755)
        environment = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}")
        result = subprocess.run(
            ["/bin/bash", str(CHECK)],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        return result.returncode, result.stdout


class CheckUISessionTests(unittest.TestCase):
    def test_runner_unlocked_and_another_user_locked_passes(self):
        status, output = run_check(
            [session("other", 258, False, True), session("runner", 257, True, False)]
        )
        self.assertEqual(status, 0, output)
        self.assertIn("Console session 257 of runner: the screen is not locked.", output)

    def test_runner_locked_fails_and_names_the_session(self):
        status, output = run_check(
            [session("other", 258, False, False), session("runner", 257, True, True)]
        )
        self.assertEqual(status, 1, output)
        self.assertIn("the screen of the console session 257 of runner is locked", output)

    def test_session_of_the_runner_off_the_console_does_not_count(self):
        status, output = run_check(
            [session("runner", 259, False, True), session("runner", 257, True, False)]
        )
        self.assertEqual(status, 0, output)

    def test_no_console_session_of_the_runner_warns_and_passes(self):
        status, output = run_check([session("other", 258, True, True)])
        self.assertEqual(status, 0, output)
        self.assertIn("warning: IOConsoleUsers has no session of runner on the console", output)


if __name__ == "__main__":
    unittest.main()
