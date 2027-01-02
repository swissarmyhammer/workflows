#!/usr/bin/env python3
"""Tests of .github/actions/swift-test/check_swift_test_summaries.py.

Run: python3 -I tests/swift-test-summaries/test_swift_test_summaries.py

The fixtures are recorded from `swift test` (Swift 6.4.4): `.jsonl` is the event stream, `.log`
the console with the build lines removed. The package has four test targets: SwiftOnlyTests
(Swift Testing: a parameterized, a skipped, a known-issue, a warning and two plain tests),
MixedTests (one test of each library), XCOnlyTests (two XCTest tests) and EmptyTests (no test).

- `full-run`: each test passed.
- `native-run`: the same with `--build-system native`, which runs all targets in one process.
- `failed-run`: `mayFail()` failed.
- `exited-run`: `mayExit()` called `exit(0)`, and `swift test` exited 0.
- `exited-xctest-run`: an XCTest test called `exit(0)`, and `swift test` exited 0.
- `xctest-only-selection`: `--filter XCOnlyTests`.
- `no-match-selection`: a `--filter` that matches no test.
- `disabled-target`: a second package, in which each test of OffTests is disabled.
"""

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
# Write no __pycache__ beside the check, in this repository or in a runner's copy of the action.
sys.dont_write_bytecode = True

from action_support import (  # noqa: E402  (the path above must come first)
    CHECK,
    TARGETS,
    fixture,
    manifest,
    processes,
    without_last_process,
)

spec = importlib.util.spec_from_file_location("check_swift_test_summaries", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

FAILED_TEST = "SwiftOnlyTests.Carets/mayFail()"
EXITED_TEST = "SwiftOnlyTests.Carets/mayExit()"
# The lines that XCTest prints for a run with no test.
EMPTY_XCTEST_RUN = """\
Test Suite 'Selected tests' started at 2027-01-01 16:40:33.170.
Test Suite 'Selected tests' passed at 2027-01-01 16:40:33.178.
\t Executed 0 tests, with 0 failures (0 unexpected) in 0.000 (0.002) seconds
"""


def without_process_of(target, events):
    """Return ``events`` without the process that ran the tests of ``target``."""
    return "".join(part for part in processes(events) if f'"testID":"{target}.' not in part)


def without_kind(kind, events):
    """Return ``events`` without the records of the event ``kind``."""
    lines = events.splitlines(keepends=True)
    return "".join(line for line in lines if json.loads(line)["payload"]["kind"] != kind)


def problems(events, targets=None, console=None, **options):
    """Return the problems of the text ``events``, as the command finds them."""
    return check.check(events.splitlines(), targets, console, **options).problems


class EventStreamTests(unittest.TestCase):
    """The verdict on the tests of Swift Testing."""

    def test_a_full_run_passes(self):
        """Parameterized, skipped and known-issue tests, a warning, and a target with no test."""
        self.assertEqual(problems(fixture("full-run.jsonl"), TARGETS, fixture("full-run.log")), [])

    def test_one_process_for_all_targets_passes(self):
        """The native build system gives one run."""
        self.assertEqual(problems(fixture("native-run.jsonl"), ("SwiftOnlyTests", "MixedTests")), [])

    def test_a_failed_test_is_named_with_its_issue(self):
        """The console can lose the line of the failure."""
        found = "\n".join(problems(fixture("failed-run.jsonl"), TARGETS))
        self.assertIn(FAILED_TEST, found)
        self.assertIn("Expectation failed", found)

    def test_a_failed_run_with_no_issue_fails(self):
        """The end of the run alone tells of the failure."""
        found = problems(without_kind("issueRecorded", fixture("failed-run.jsonl")), TARGETS)
        self.assertEqual(len(found), 1)
        self.assertIn("failed after", found[0])

    def test_a_run_cut_off_before_another_run_names_its_test(self):
        """`swift test` exits 0 for a test that calls `exit(0)`."""
        found = problems(fixture("exited-run.jsonl"), TARGETS)
        self.assertEqual(len(found), 1)
        self.assertIn(EXITED_TEST, found[0])

    def test_a_test_that_ended_is_not_named_for_a_run_cut_off(self):
        """Only the tests that can have stopped the run are named."""
        self.assertNotIn("MixedTests", "\n".join(problems(fixture("exited-run.jsonl"), TARGETS)))

    def test_a_second_run_cut_off_names_only_its_own_tests(self):
        """The tests that were open in the first run cannot have stopped the second."""
        other_run = fixture("exited-run.jsonl").replace("SwiftOnlyTests", "OtherTests")
        found = problems(fixture("exited-run.jsonl") + other_run)
        self.assertEqual(len(found), 2)
        self.assertIn(EXITED_TEST, found[0])
        self.assertIn("OtherTests", found[1])
        self.assertNotIn("SwiftOnlyTests", found[1])

    def test_a_last_run_cut_off_fails(self):
        """No other run follows."""
        events = fixture("full-run.jsonl")
        last_end = events.splitlines(keepends=True)[-1]
        self.assertEqual(len(problems(events.removesuffix(last_end), TARGETS)), 1)

    def test_an_end_with_no_start_fails(self):
        """The stream is not whole."""
        last_end = fixture("full-run.jsonl").splitlines(keepends=True)[-1]
        self.assertTrue(problems(fixture("full-run.jsonl") + last_end))

    def test_a_missing_target_is_named(self):
        """The process of one test target wrote nothing."""
        found = "\n".join(problems(without_process_of("MixedTests", fixture("full-run.jsonl")), TARGETS))
        self.assertIn("3 test runs", found)
        self.assertIn("MixedTests", found)
        self.assertNotIn("SwiftOnlyTests", found)

    def test_a_target_missing_from_the_one_native_run_is_named(self):
        """The count of runs tells nothing with the native build system."""
        found = "\n".join(problems(fixture("native-run.jsonl"), ("SwiftOnlyTests", "MixedTests", "LostTests")))
        self.assertIn("LostTests", found)

    def test_a_target_that_named_its_tests_and_ran_none_fails(self):
        """Also when the count of runs is correct, and with no list of targets."""
        events = without_kind("testStarted", fixture("full-run.jsonl"))
        self.assertIn("MixedTests", "\n".join(problems(events)))

    def test_more_runs_than_targets_fail(self):
        """A count that the package cannot give, though each target ran."""
        found = problems(fixture("full-run.jsonl"), ("SwiftOnlyTests", "MixedTests"))
        self.assertEqual(found, ["4 test runs started, 2 expected: one for each test target"])

    def test_a_target_whose_tests_are_all_disabled_passes(self):
        """Its process ran, and each of its tests is skipped."""
        self.assertEqual(problems(fixture("disabled-target.jsonl"), ("LiveTests", "OffTests")), [])

    def test_a_target_name_that_is_no_identifier_is_found(self):
        """A test ID has the module name: `Mixed-Tests` is the module `Mixed_Tests`."""
        events = fixture("native-run.jsonl").replace("MixedTests", "Mixed_Tests")
        self.assertEqual(problems(events, ("SwiftOnlyTests", "Mixed-Tests")), [])

    def test_a_cut_record_fails(self):
        """A process that was killed can leave half a line."""
        events = fixture("full-run.jsonl")
        self.assertTrue(problems(events + events[:40], TARGETS))

    def test_no_test_fails(self):
        """Each run passed with no test in it."""
        self.assertTrue(problems(fixture("no-match-selection.jsonl"), console=fixture("no-match-selection.log")))

    def test_no_test_passes_where_it_is_allowed(self):
        """The last shard can have no test left."""
        self.assertEqual(problems(fixture("no-match-selection.jsonl"), may_be_empty=True), [])

    def test_an_empty_stream_fails(self):
        """It shows no result at all."""
        self.assertTrue(problems(""))

    def test_a_target_with_no_swift_testing_test_is_told(self):
        """It is correct, and a person can see it."""
        found = check.check(fixture("full-run.jsonl").splitlines(), TARGETS, fixture("full-run.log")).notes
        self.assertEqual(len(found), 1)
        self.assertIn("XCOnlyTests, EmptyTests", found[0])


class SelectionTests(unittest.TestCase):
    """A run with a filter or a skip: SwiftPM starts one run for each test target also then."""

    def test_a_target_that_the_selection_leaves_out_passes(self):
        """It has a run with no test, and nothing to tell a person."""
        events = fixture("xctest-only-selection.jsonl").splitlines()
        found = check.check(events, TARGETS, fixture("xctest-only-selection.log"), selected=True)
        self.assertEqual(found, check.Findings())

    def test_a_lost_run_fails_and_the_targets_it_can_be_are_named(self):
        """A test argument that calls `exit(0)` ends the process before its first record."""
        events = without_process_of("MixedTests", fixture("full-run.jsonl"))
        found = "\n".join(problems(events, TARGETS, selected=True))
        self.assertIn("3 test runs started, 4 expected", found)
        self.assertIn("MixedTests, XCOnlyTests, EmptyTests", found)
        self.assertNotIn("SwiftOnlyTests", found)

    def test_a_selection_with_no_xctest_test_passes(self):
        """SwiftPM then starts no XCTest run at all."""
        self.assertEqual(problems(fixture("full-run.jsonl"), TARGETS, "", selected=True), [])

    def test_a_lost_xctest_run_fails(self):
        """When one XCTest test is selected, SwiftPM starts an XCTest run for each test target."""
        console = EMPTY_XCTEST_RUN * (len(TARGETS) - 1)
        found = problems(fixture("full-run.jsonl"), TARGETS, console, selected=True)
        self.assertEqual(found, ["XCTest: 3 runs started, 4 expected"])


class ConsoleTests(unittest.TestCase):
    """The console is read for XCTest only, which writes no event stream."""

    def test_lost_lines_of_swift_testing_pass(self):
        """SwiftPM dropped each start and each summary, and each test passed."""
        console = "".join(
            line for line in fixture("full-run.log").splitlines(keepends=True) if "Test run" not in line
        )
        self.assertEqual(problems(fixture("full-run.jsonl"), TARGETS, console), [])

    def test_an_xctest_run_cut_off_fails(self):
        """`swift test` exits 0 for an XCTest test that calls `exit(0)`."""
        found = problems(fixture("exited-xctest-run.jsonl"), TARGETS, fixture("exited-xctest-run.log"))
        self.assertTrue(any(message.startswith("XCTest:") for message in found), found)

    def test_a_last_xctest_run_cut_off_fails(self):
        """No other run follows, and no list of targets tells how many must."""
        console, _, _ = fixture("full-run.log").rpartition("Test Suite 'All tests' passed at ")
        self.assertEqual(
            problems(fixture("full-run.jsonl"), console=console), ["XCTest: the last run printed no summary"]
        )

    def test_a_summary_of_an_xctest_run_with_no_start_fails(self):
        """The console is then not whole."""
        found = problems(fixture("full-run.jsonl"), console=EMPTY_XCTEST_RUN.partition("\n")[2])
        self.assertEqual(found, ["XCTest: line 1: a summary of a run that did not start"])

    def test_xctest_runs_with_no_test_do_not_count_as_a_test(self):
        """Each run has its summary, and nothing was measured."""
        found = problems(fixture("no-match-selection.jsonl"), console=EMPTY_XCTEST_RUN * len(TARGETS))
        self.assertEqual(found, ["no test ran"])

    def test_a_missing_xctest_run_fails(self):
        """One run for each test target, also for a target with no XCTest test."""
        console = "".join(
            line for line in fixture("full-run.log").splitlines(keepends=True) if "'All tests'" not in line
        )
        self.assertIn(
            "XCTest: 0 runs started, 4 expected", problems(fixture("full-run.jsonl"), TARGETS, console)
        )

    def test_a_selection_of_xctest_alone_passes(self):
        """The event stream then has no test."""
        found = problems(fixture("xctest-only-selection.jsonl"), console=fixture("xctest-only-selection.log"))
        self.assertEqual(found, [])


class CommandTests(unittest.TestCase):
    """The check as a command: its exit status and what it prints."""

    def setUp(self):
        """Make a folder for the files of the command."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = pathlib.Path(directory.name)

    def run_check(self, events, *options, environment=None):
        """Run the check on the text ``events`` (``None`` for no file) with ``options``; return
        the process."""
        path = self.folder / "events.jsonl"
        if events is not None:
            path.write_text(events, encoding="utf-8")
        package = self.folder / "manifest.json"
        package.write_text(manifest(*TARGETS), encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-I", str(CHECK), str(path), "--manifest", str(package), *options],
            capture_output=True, text=True, env=environment or {}, check=False,
        )

    def test_good_results_exit_0(self):
        """A caller goes by the exit status, and a good run prints no error."""
        result = self.run_check(fixture("full-run.jsonl"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    def test_a_problem_exits_1_and_is_plain_text_outside_ci(self):
        """On a Mac of ours, a person reads the line in a terminal."""
        result = self.run_check(fixture("failed-run.jsonl"))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith("check_swift_test_summaries: "), result.stderr)

    def test_a_problem_is_an_error_annotation_of_one_line_in_ci(self):
        """GitHub ends an annotation at the end of its line."""
        events = fixture("failed-run.jsonl").replace("Expectation failed", r"100%\nExpectation failed")
        result = self.run_check(events, environment={"GITHUB_ACTIONS": "true"})
        self.assertIn("100%25%0AExpectation failed", result.stderr)
        for line in result.stderr.splitlines():
            self.assertTrue(line.startswith("::error::"), line)

    def test_a_lost_run_of_a_selection_exits_1(self):
        """`--selected` keeps the count of the runs."""
        events = fixture("xctest-only-selection.jsonl")
        arguments = ("--selected", "--may-be-empty")
        self.assertEqual(self.run_check(events, *arguments).returncode, 0)
        self.assertEqual(self.run_check(without_last_process(events), *arguments).returncode, 1)

    def test_a_selection_needs_no_manifest(self):
        """One native run for the package cannot tell what the selection left out."""
        path = self.folder / "events.jsonl"
        for name, status in (("full-run.jsonl", 0), ("failed-run.jsonl", 1)):
            with self.subTest(name=name):
                path.write_text(fixture(name), encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, "-I", str(CHECK), str(path), "--selected"], capture_output=True, check=False
                )
                self.assertEqual(result.returncode, status, result.stderr)

    def test_a_missing_stream_exits_1_with_a_message(self):
        """`swift test` ended before a test process wrote its events."""
        result = self.run_check(None)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_line_separator_inside_a_record_does_not_cut_it(self):
        """Only a newline ends a record."""
        events = fixture("full-run.jsonl").replace("careful", "care\u2028ful")
        self.assertEqual(self.run_check(events).returncode, 0)


if __name__ == "__main__":
    unittest.main()
