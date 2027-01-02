#!/usr/bin/env python3
"""Tests of the results that .github/actions/swift-test/action.yml gives for one `swift test`.

Run: python3 -I tests/swift-test-summaries/test_action_results.py

Each test runs the shell script of the action with a `swift` that prints a console, writes an
event stream and exits with a status. The fixtures are recorded: see
test_swift_test_summaries.py.
"""

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

from action_support import (  # noqa: E402  (the path above must come first)
    EVENT_STREAM,
    TARGETS,
    fixture,
    manifest,
    run_action,
    without_last_process,
)

# The inputs that select tests, as the script gets them.
SELECTIONS = ("SWIFT_TEST_FILTER", "SWIFT_TEST_SKIP")
# A status of a `swift test` that failed, unlike each status the action gives itself.
FAILED_STATUS = 7
SWIFT = """#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$1" = package ]; then cat "$MANIFEST"; exit; fi
# With a sampler: do not end before it waits.
until [ "${SWIFT_TEST_SAMPLE_AFTER_MINUTES:-0}" = 0 ] || [ -e "$SLEEPING" ]; do
  /bin/sleep 0.05
done
grep -v '^warning: ' "$CONSOLE"
grep '^warning: ' "$CONSOLE" >&2
while [ "$#" -gt 0 ]; do
  if [ "$1" = --event-stream-output-path ] && [ -e "$EVENTS" ]; then cat "$EVENTS" > "$2"; fi
  shift
done
exit "$STATUS"
"""
# A `mktemp` whose folder the test knows.
MKTEMP = """#!/bin/bash
mkdir "$WORK" && echo "$WORK"
"""
# The `sleep` of the sampler: it ends when the step has ended, and no time decides. The sampler is
# its parent, and the parent of the sampler is the step: when the step ends, the sampler has
# another parent or is gone. A sampler that still lives then works on, and it holds the output of
# the step open, so the test sees all that it does.
SLEEP = """#!/bin/bash
step="$(ps -o ppid= -p "$PPID")"
touch "$SLEEPING"
while [ "$(ps -o ppid= -p "$PPID")" = "$step" ]; do /bin/sleep 0.05; done
"""
# A test of FoundationModelsLlamaCpp has the text of the warning in its argument.
TEXT_IN_A_TEST_NAME = """\
◇ Test run started.
◇ Test case passing 1 argument line → "if grep -q 'No matching test cases were run' "$log"; then" to "the script holds each required line" started.
✔ Test run with 1 test in 1 suite passed after 0.001 seconds.
"""


def without_xctest(console):
    """Return ``console`` without the start and the end of each XCTest run."""
    return "".join(line for line in console.splitlines(keepends=True) if "'All tests'" not in line)


class ActionResultTests(unittest.TestCase):
    """The step is green only when the event stream and the status of `swift test` are."""

    def run_step(self, events, console, status=0, **inputs):
        """Run the script with a `swift test` that gives these results; ``None`` for
        ``events`` writes no stream. ``self.calls`` then has the arguments of each `swift`."""
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("mktemp", MKTEMP), ("sleep", SLEEP)):
                program = pathlib.Path(folder, name)
                program.write_text(text, encoding="utf-8")
                program.chmod(0o755)
            files = {"MANIFEST": manifest(*TARGETS), "CONSOLE": console, "EVENTS": events}
            work = pathlib.Path(folder, "work")
            paths = {
                "WORK": str(work),
                "SLEEPING": str(pathlib.Path(folder, "sleeping")),
                "RUNNER_TEMP": folder,
                "GITHUB_WORKSPACE": folder,
            }
            for name, text in files.items():
                path = pathlib.Path(folder, name)
                paths[name] = str(path)
                if text is not None:
                    path.write_text(text, encoding="utf-8")
            calls = pathlib.Path(folder, "calls.txt")
            result = run_action(folder, SWIFT, STATUS=str(status), CALLS=str(calls), **paths, **inputs)
            self.calls = calls.read_text(encoding="utf-8").splitlines()
            self.assertFalse(work.exists(), "the step left its temporary folder")
            self.assertFalse(pathlib.Path(folder, "test-hang-samples").exists(), "the step took a sample")
            return result

    def test_a_full_run_gives_an_event_stream_file_and_names_a_target_with_no_test(self):
        """A person sees which target has no test, for it can have lost its tests."""
        result = self.run_step(fixture("full-run.jsonl"), fixture("full-run.log"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(self.calls[1], "^test " + EVENT_STREAM.pattern + "$")
        self.assertIn("no Swift Testing test in the test targets XCOnlyTests, EmptyTests", result.stdout)

    def test_a_run_that_ends_in_time_takes_no_sample(self):
        """The sampler ends with the step: later it would kill the tests of another step."""
        result = self.run_step(
            fixture("full-run.jsonl"), fixture("full-run.log"), SWIFT_TEST_SAMPLE_AFTER_MINUTES="1"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("still running", result.stdout)

    def test_a_green_run_with_a_cut_console_passes(self):
        """The console lost each line of Swift Testing."""
        console = "".join(
            line for line in fixture("full-run.log").splitlines(keepends=True) if line.isascii()
        )
        result = self.run_step(fixture("full-run.jsonl"), console)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_run_cut_off_fails_with_a_whole_console(self):
        """The console does not decide: the event stream shows a run with no end."""
        result = self.run_step(fixture("exited-run.jsonl"), fixture("full-run.log"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("SwiftOnlyTests.Carets/mayExit()", result.stderr)

    def test_a_target_that_did_not_run_fails(self):
        """`swift test` exits 0 though the process of one test target wrote nothing."""
        result = self.run_step(without_last_process(fixture("full-run.jsonl")), fixture("full-run.log"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("3 test runs started, 4 expected", result.stderr)

    def test_the_targets_come_from_the_package_under_test(self):
        """A nested package has other test targets than the root package."""
        self.run_step(fixture("full-run.jsonl"), fixture("full-run.log"), SWIFT_TEST_PACKAGE_PATH="Nested")
        self.assertEqual(self.calls[0], "package --package-path Nested --ignore-lock dump-package")

    def test_an_xctest_run_cut_off_fails(self):
        """XCTest writes no event stream, so the action gives the console to the check too."""
        result = self.run_step(fixture("exited-xctest-run.jsonl"), fixture("exited-xctest-run.log"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("XCTest: ", result.stderr)

    def test_no_event_stream_fails(self):
        """A whole console does not stand in for the results."""
        self.assertEqual(self.run_step(None, fixture("full-run.log")).returncode, 1)

    def test_a_failed_test_is_named_when_the_console_lost_it(self):
        """A person must find the failure in the log of the job."""
        result = self.run_step(fixture("failed-run.jsonl"), "", status=FAILED_STATUS)
        self.assertEqual(result.returncode, FAILED_STATUS)
        self.assertIn("SwiftOnlyTests.Carets/mayFail()", result.stderr)

    def test_a_failed_swift_test_with_green_results_fails(self):
        """`swift test` can fail for a cause that the results do not show, as an XCTest failure."""
        result = self.run_step(fixture("full-run.jsonl"), fixture("full-run.log"), status=FAILED_STATUS)
        self.assertEqual(result.returncode, FAILED_STATUS)

    def test_a_selection_does_not_need_a_test_of_each_target(self):
        """A target that the selection leaves out has a run with no test."""
        for selection in SELECTIONS:
            with self.subTest(selection=selection):
                result = self.run_step(
                    fixture("xctest-only-selection.jsonl"),
                    fixture("xctest-only-selection.log"),
                    **{selection: "Some"},
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_selection_with_no_xctest_test_passes(self):
        """SwiftPM then starts no XCTest run at all."""
        for selection in SELECTIONS:
            with self.subTest(selection=selection):
                result = self.run_step(
                    fixture("full-run.jsonl"), without_xctest(fixture("full-run.log")), **{selection: "Some"}
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_full_run_that_lost_each_xctest_run_fails(self):
        """Only a selector can leave them out; a workflow gives an empty input as blank text."""
        console = without_xctest(fixture("full-run.log"))
        for inputs in ({}, *({selection: " \n"} for selection in SELECTIONS)):
            with self.subTest(inputs=inputs):
                result = self.run_step(fixture("full-run.jsonl"), console, **inputs)
                self.assertEqual(result.returncode, 1)
                self.assertIn("XCTest: 0 runs started, 4 expected", result.stderr)

    def test_a_target_that_did_not_run_fails_a_selection(self):
        """SwiftPM starts one run for each test target also with a filter or a skip."""
        for selection in SELECTIONS:
            with self.subTest(selection=selection):
                result = self.run_step(
                    without_last_process(fixture("xctest-only-selection.jsonl")),
                    fixture("xctest-only-selection.log"),
                    **{selection: "Some"},
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("3 test runs started, 4 expected", result.stderr)

    def test_a_selection_cut_off_fails(self):
        """A selector does not switch off the check of the runs."""
        result = self.run_step(fixture("exited-run.jsonl"), fixture("full-run.log"), SWIFT_TEST_FILTER="Some")
        self.assertEqual(result.returncode, 1)

    def test_a_run_with_no_test_fails(self):
        """`swift test` exits 0 when the selectors match nothing, as after a target was renamed."""
        result = self.run_step(
            fixture("no-match-selection.jsonl"), fixture("no-match-selection.log"), SWIFT_TEST_FILTER="Some"
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("matched no test case: this run measured nothing", result.stdout)

    def test_a_test_with_the_text_of_the_warning_in_its_name_passes(self):
        """Only a line that starts with the warning tells that no test matched."""
        result = self.run_step(fixture("full-run.jsonl"), TEXT_IN_A_TEST_NAME, SWIFT_TEST_FILTER="Some")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
