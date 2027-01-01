#!/usr/bin/env python3
"""Tests of the `shards` input of .github/actions/swift-test/action.yml.

Run: python3 -I tests/swift-test-summaries/test_shards.py

Each test runs the shell script of the action with a `swift` that records its arguments. A
`swift test` of that program waits until as many of them run as the test expects, so a test
passes only when the shards run at the same time.
"""

import pathlib
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.dont_write_bytecode = True

from action_support import fixture, run_action  # noqa: E402  (the path above must come first)

# The options that give each `swift test` its own event stream file.
EVENT_STREAM = re.compile(r"--event-stream-output-path (\S+) --event-stream-version \S+ ")
# `swift test` fails with FAIL in its arguments, matches no test with NONE, and ends in the
# middle of its tests with CUT. The text of the lock message has no line end, as in SwiftPM 6.4.4.
SWIFT = r"""#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$1" != "test" ]; then exit 0; fi
touch "$MEET/$$"
while [ "$(ls "$MEET" | wc -l)" -lt "$SHARDS_EXPECTED" ]; do sleep 0.05; done
printf 'Another instance of SwiftPM is already running, but this will be ignored since `--ignore-lock` has been passed'
stream="$(echo "$*" | sed -n "s/.*--event-stream-output-path \([^ ]*\).*/\1/p")"
if [[ "$*" == *"$NO_MATCH"* ]]; then
  cat "$NO_MATCH_EVENTS" > "$stream"
  echo "warning: No matching test cases were run"
  exit 0
fi
echo "◇ Test run started."
if [[ "$*" == *"--filter CUT"* ]]; then cat "$CUT_EVENTS" > "$stream"; exit 0; fi
if [[ "$*" == *"--filter FAIL"* ]]; then cat "$FAIL_EVENTS" > "$stream"; exit 1; fi
cat "$PASS_EVENTS" > "$stream"
echo "✔ Test run with 1 test in 1 suite passed after 0.001 seconds."
"""


class ShardsTests(unittest.TestCase):
    def run_action(self, shards, expected, no_match="--filter NONE", **inputs):
        """Run the script with `shards`; return its result and the calls of `swift`."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "meet").mkdir()
            calls = root / "calls.txt"
            calls.touch()
            events = {
                "PASS_EVENTS": "full-run.jsonl",
                "FAIL_EVENTS": "failed-run.jsonl",
                "CUT_EVENTS": "exited-run.jsonl",
                "NO_MATCH_EVENTS": "no-match-selection.jsonl",
            }
            for variable, name in events.items():
                path = root / name
                path.write_text(fixture(name), encoding="utf-8")
                events[variable] = str(path)
            result = run_action(
                folder,
                SWIFT,
                CALLS=str(calls),
                MEET=str(root / "meet"),
                SHARDS_EXPECTED=str(expected),
                NO_MATCH=no_match,
                SWIFT_TEST_SHARDS=shards,
                **events,
                **inputs,
            )
            return result, calls.read_text(encoding="utf-8").splitlines()

    def test_each_line_and_the_rest_run_at_the_same_time_after_one_build(self):
        result, calls = self.run_action(
            "One Two\n\n  Three\n", expected=3,
            SWIFT_TEST_PACKAGE_PATH="Nested", SWIFT_TEST_SKIP="Slow", SWIFT_TEST_NO_PARALLEL="true",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[0], "build --package-path Nested --build-tests")
        options = "test --skip-build --ignore-lock --package-path Nested --skip Slow --no-parallel "
        streams = [EVENT_STREAM.search(call).group(1) for call in calls[1:]]
        self.assertEqual(len(set(streams)), 3)
        self.assertCountEqual([EVENT_STREAM.sub("", call) for call in calls[1:]], [
            options + "--filter One --filter Two",
            options + "--filter Three",
            options + "--skip One --skip Two --skip Three",
        ])
        self.assertIn("[shard 3] ✔ Test run with 1 test", result.stdout)

    def test_a_shard_that_fails_fails_the_step_and_the_others_end(self):
        result, _ = self.run_action("FAIL\nTwo", expected=3)
        self.assertEqual(result.returncode, 1)
        self.assertIn("these shards of 3 failed: 1\n", result.stdout)
        self.assertIn("[shard 2] ended with status 0", result.stdout)
        self.assertIn("[shard 3] ended with status 0", result.stdout)

    def test_a_line_that_selects_no_test_fails(self):
        result, _ = self.run_action("One\nNONE", expected=3)
        self.assertEqual(result.returncode, 1)
        self.assertIn("matched no test case: this shard measured nothing", result.stdout)
        self.assertIn("these shards of 3 failed: 2\n", result.stdout)

    def test_lines_that_select_every_test_leave_an_empty_rest(self):
        result, _ = self.run_action("One\nTwo", expected=3, no_match="--skip One")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing is left for this shard", result.stdout)

    def test_a_shard_cut_off_in_its_tests_fails(self):
        result, _ = self.run_action("CUT", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("SwiftOnlyTests.Carets/mayExit()", result.stderr)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_shards_with_a_filter_stop(self):
        result, calls = self.run_action("One", expected=2, SWIFT_TEST_FILTER="Two")
        self.assertEqual(result.returncode, 1)
        self.assertIn("shards cannot be combined with filter", result.stdout)
        self.assertEqual(calls, [])

    def test_blank_shards_run_one_process(self):
        result, calls = self.run_action(" \n", expected=1, SWIFT_TEST_FILTER="One")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([EVENT_STREAM.sub("", call) for call in calls], ["test --filter One"])


if __name__ == "__main__":
    unittest.main()
