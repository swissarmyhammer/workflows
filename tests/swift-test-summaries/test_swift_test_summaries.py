#!/usr/bin/env python3
"""Tests of .github/actions/swift-test/check_swift_test_summaries.py.

Run: python3 -I tests/swift-test-summaries/test_swift_test_summaries.py

The fixtures are the output of `swift test` (SwiftPM 6.4.2) for a package with one XCTest
target and one Swift Testing target, with the build lines removed. `full-run.log` is a full
run, `xctest-only-selection.log` is a run with `--filter` that selects only the XCTest
target. The other fixtures are `full-run.log` with lines removed, as SwiftPM removes them
when it drops a chunk that splits a UTF-8 character.
"""

import importlib.util
import pathlib
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
CHECK = HERE.parent.parent / ".github" / "actions" / "swift-test" / "check_swift_test_summaries.py"

# Write no __pycache__ beside the check, in this repository or in a runner's copy of the action.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("check_swift_test_summaries", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def fixture(name):
    """Return the text of the fixture log ``name``."""
    return (FIXTURES / name).read_text(encoding="utf-8")


class ProblemsTests(unittest.TestCase):
    def test_full_run_with_the_target_count_passes(self):
        self.assertEqual(check.problems(fixture("full-run.log"), expected_runs=2), [])

    def test_failed_run_with_its_summary_passes(self):
        self.assertEqual(check.problems(fixture("failed-run.log"), expected_runs=2), [])

    def test_selection_with_no_swift_testing_run_passes_with_no_count(self):
        self.assertEqual(check.problems(fixture("xctest-only-selection.log")), [])

    def test_lost_swift_testing_summary_fails(self):
        found = check.problems(fixture("lost-summary.log"))
        self.assertTrue(any("a run started before the run before it printed its summary" in message for message in found), found)

    def test_lost_summary_of_the_last_run_fails(self):
        log = fixture("full-run.log")
        last_summary = "Test run with 0 tests in 0 suites passed after 0.001 seconds."
        self.assertIn(last_summary, log)
        found = check.problems(log.replace(last_summary, ""))
        self.assertIn("Swift Testing: end of log: the last run printed no summary", found)

    def test_lost_xctest_summary_fails(self):
        found = check.problems(fixture("lost-xctest-summary.log"))
        self.assertTrue(any(message.startswith("XCTest:") for message in found), found)

    def test_lost_run_boundary_fails_only_with_the_target_count(self):
        log = fixture("lost-run-boundary.log")
        self.assertEqual(check.problems(log), [])
        self.assertIn("Swift Testing: 1 runs started, 2 expected", check.problems(log, expected_runs=2))

    def test_summary_with_no_start_fails(self):
        found = check.problems("􁁛  Test run with 1 test in 0 suites passed after 0.001 seconds.\n")
        self.assertIn("Swift Testing: line 1: a summary line with no run that started", found)

    def test_wrong_target_count_fails(self):
        found = check.problems(fixture("full-run.log"), expected_runs=3)
        self.assertIn("Swift Testing: 2 runs started, 3 expected", found)
        self.assertIn("XCTest: 2 runs started, 3 expected", found)


class CommandTests(unittest.TestCase):
    def run_check(self, *arguments):
        return subprocess.run(
            [sys.executable, "-I", str(CHECK), *arguments], capture_output=True, text=True
        )

    def test_good_log_exits_0(self):
        result = self.run_check(str(FIXTURES / "full-run.log"), "--expected-runs", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_lost_summary_exits_1_with_an_error_annotation(self):
        result = self.run_check(str(FIXTURES / "lost-summary.log"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::", result.stderr)


if __name__ == "__main__":
    unittest.main()
