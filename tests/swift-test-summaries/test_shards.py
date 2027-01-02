#!/usr/bin/env python3
"""Tests of the `shards` input of .github/actions/swift-test/action.yml.

Run: python3 -I tests/swift-test-summaries/test_shards.py

Each test runs the shell script of the action with a `swift` that records its arguments. A
`swift test` of that program waits until as many of them run as the test expects, so a test
passes only when the shards run at the same time.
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

# `swift test` fails with FAIL in its arguments, matches no test with NONE, ends in the middle of
# its tests with CUT and of its XCTest tests with XCTEST, and loses the run of one test target
# with LOST. With BROKEN it fails though its event stream is good, and with EMPTY it runs no test
# and gives no warning. The text of the lock message has no line end, as in SwiftPM 6.4.4.
SWIFT = r"""#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$1" = package ]; then cat "$MANIFEST"; fi
if [ "$1" != "test" ]; then exit 0; fi
touch "$MEET/$$"
while [ "$(ls "$MEET" | wc -l)" -lt "$SHARDS_EXPECTED" ]; do
  if [ "$SECONDS" -gt 20 ]; then echo "the other shards did not start"; exit 1; fi
  sleep 0.05
done
printf 'Another instance of SwiftPM is already running, but this will be ignored since `--ignore-lock` has been passed'
stream="$(echo "$*" | sed -n "s/.*--event-stream-output-path \([^ ]*\).*/\1/p")"
if [[ "$*" == *"$NO_MATCH"* ]]; then
  cat "$NO_MATCH_EVENTS" > "$stream"
  echo "warning: No matching test cases were run" >&2
  exit 0
fi
echo "◇ Test run started."
if [[ "$*" == *"--filter CUT"* ]]; then cat "$CUT_EVENTS" > "$stream"; exit 0; fi
if [[ "$*" == *"--filter EMPTY"* ]]; then cat "$NO_MATCH_EVENTS" > "$stream"; exit 0; fi
if [[ "$*" == *"--filter BROKEN"* ]]; then cat "$PASS_EVENTS" > "$stream"; exit 1; fi
if [[ "$*" == *"--filter LOST"* ]]; then cat "$LOST_EVENTS" > "$stream"; exit 0; fi
if [[ "$*" == *"--filter XCTEST"* ]]; then cat "$XCTEST_EVENTS" > "$stream"; cat "$XCTEST_CONSOLE"; exit 0; fi
if [[ "$*" == *"--filter FAIL"* ]]; then cat "$FAIL_EVENTS" > "$stream"; exit 1; fi
cat "$PASS_EVENTS" > "$stream"
echo "✔ Test run with 1 test in 1 suite passed after 0.001 seconds."
"""


class ShardsTests(unittest.TestCase):
    """The shards run together, and each of them must be green."""

    def run_action(self, shards, expected, no_match="--filter NONE", no_match_events=None, **inputs):
        """Run the script with `shards`; return its result and the calls of `swift`. The run
        that matches no test, the one with `no_match`, writes `no_match_events`."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "meet").mkdir()
            calls = root / "calls.txt"
            calls.touch()
            files = {
                "MANIFEST": manifest(*TARGETS),
                "PASS_EVENTS": fixture("full-run.jsonl"),
                "FAIL_EVENTS": fixture("failed-run.jsonl"),
                "CUT_EVENTS": fixture("exited-run.jsonl"),
                "LOST_EVENTS": without_last_process(fixture("full-run.jsonl")),
                "XCTEST_EVENTS": fixture("exited-xctest-run.jsonl"),
                "XCTEST_CONSOLE": fixture("exited-xctest-run.log"),
                "NO_MATCH_EVENTS": no_match_events or fixture("no-match-selection.jsonl"),
            }
            paths = {}
            for variable, text in files.items():
                path = root / variable
                path.write_text(text, encoding="utf-8")
                paths[variable] = str(path)
            result = run_action(
                folder,
                SWIFT,
                CALLS=str(calls),
                MEET=str(root / "meet"),
                SHARDS_EXPECTED=str(expected),
                NO_MATCH=no_match,
                SWIFT_TEST_SHARDS=shards,
                **paths,
                **inputs,
            )
            return result, calls.read_text(encoding="utf-8").splitlines()

    def test_each_line_and_the_rest_run_at_the_same_time_after_one_build(self):
        """Each shard gets the options of the step, and its own event stream file."""
        result, calls = self.run_action(
            "One Two\n\n  Three\n", expected=3,
            SWIFT_TEST_PACKAGE_PATH="Nested", SWIFT_TEST_SKIP="Slow", SWIFT_TEST_NO_PARALLEL="true",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[:2], [
            "package --package-path Nested --ignore-lock dump-package",
            "build --package-path Nested --build-tests",
        ])
        options = "test --skip-build --ignore-lock --package-path Nested --skip Slow --no-parallel "
        streams = [EVENT_STREAM.search(call).group(1) for call in calls[2:]]
        self.assertEqual(len(set(streams)), 3)
        self.assertCountEqual([EVENT_STREAM.sub("", call) for call in calls[2:]], [
            options + "--filter One --filter Two",
            options + "--filter Three",
            options + "--skip One --skip Two --skip Three",
        ])
        self.assertIn("[shard 3] ✔ Test run with 1 test", result.stdout)

    def test_a_shard_that_fails_fails_the_step_and_the_others_end(self):
        """One failure must not hide another."""
        result, _ = self.run_action("FAIL\nTwo", expected=3)
        self.assertEqual(result.returncode, 1)
        self.assertIn("these shards of 3 failed: 1\n", result.stdout)
        self.assertIn("[shard 2] ended with status 0", result.stdout)
        self.assertIn("[shard 3] ended with status 0", result.stdout)

    def test_a_line_that_selects_no_test_fails(self):
        """A suite that was renamed away would leave the line with nothing to measure."""
        result, _ = self.run_action("One\nNONE", expected=3)
        self.assertEqual(result.returncode, 1)
        self.assertIn("matched no test case: this shard measured nothing", result.stdout)
        self.assertIn("these shards of 3 failed: 2\n", result.stdout)

    def test_lines_that_select_every_test_leave_an_empty_rest(self):
        """The shard of the rest is there for new suites, so it can have no test."""
        result, _ = self.run_action("One\nTwo", expected=3, no_match="--skip One")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing is left for this shard", result.stdout)

    def test_a_shard_cut_off_in_its_tests_fails(self):
        """`swift test` exits 0 for a test that calls `exit(0)`."""
        result, _ = self.run_action("CUT", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("SwiftOnlyTests.Carets/mayExit()", result.stderr)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_a_shard_whose_xctest_run_is_cut_off_fails(self):
        """XCTest writes no event stream, and `swift test` exits 0 for its `exit(0)`."""
        result, _ = self.run_action("XCTEST", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("XCTest: ", result.stderr)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_a_shard_that_lost_the_run_of_a_target_fails(self):
        """A shard has one run for each test target, also for those that its line leaves out."""
        result, _ = self.run_action("LOST", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("3 test runs started, 4 expected", result.stderr)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_an_empty_rest_that_lost_the_run_of_a_target_fails(self):
        """A shard with no test also has one run for each test target."""
        events = without_last_process(fixture("no-match-selection.jsonl"))
        result, _ = self.run_action("One", expected=2, no_match="--skip One", no_match_events=events)
        self.assertEqual(result.returncode, 1)
        self.assertIn("these shards of 2 failed: 2\n", result.stdout)

    def test_a_shard_that_fails_with_good_results_fails(self):
        """`swift test` can fail for a cause that the results do not show."""
        result, _ = self.run_action("BROKEN", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_a_shard_with_no_test_and_no_warning_fails(self):
        """SwiftPM can lose the warning, and only the shard of the rest can be empty."""
        result, _ = self.run_action("EMPTY", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no test ran", result.stderr)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_shards_with_a_filter_stop(self):
        """`swift test` runs what any `--filter` selects, so a filter would add tests to each shard."""
        result, calls = self.run_action("One", expected=2, SWIFT_TEST_FILTER="Two")
        self.assertEqual(result.returncode, 1)
        self.assertIn("shards cannot be combined with filter", result.stdout)
        self.assertEqual(calls, [])

    def test_blank_shards_run_one_process(self):
        """A workflow gives an empty input as blank text."""
        result, calls = self.run_action(" \n", expected=1, SWIFT_TEST_FILTER="One")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([EVENT_STREAM.sub("", call) for call in calls[1:]], ["test --filter One"])


if __name__ == "__main__":
    unittest.main()
