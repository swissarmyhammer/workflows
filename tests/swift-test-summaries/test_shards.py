#!/usr/bin/env python3
"""Tests of the `shards` input of .github/actions/swift-test/action.yml.

Run: python3 -I tests/swift-test-summaries/test_shards.py

Each test runs the shell script of the action with a `swift` that records its arguments. A
`swift test` of that program waits until as many of them run as the test expects, so a test
passes only when the shards run at the same time.
"""

import pathlib
import subprocess
import tempfile
import textwrap
import unittest

ACTION = pathlib.Path(__file__).resolve().parents[2] / ".github" / "actions" / "swift-test"
# The time limit of one run of the script, in seconds: shards that run one after the other
# never meet, and the run then ends here.
LIMIT = 30
# `swift test` fails with FAIL in its arguments, matches no test with NONE, and loses its
# summary with LOST. The text of the lock message has no line end, as in SwiftPM 6.4.4.
SWIFT = r"""#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$1" != "test" ]; then exit 0; fi
touch "$MEET/$$"
while [ "$(ls "$MEET" | wc -l)" -lt "$SHARDS_EXPECTED" ]; do sleep 0.05; done
printf 'Another instance of SwiftPM is already running, but this will be ignored since `--ignore-lock` has been passed'
if [[ "$*" == *"$NO_MATCH"* ]]; then
  echo "warning: No matching test cases were run"
  exit 0
fi
echo "◇ Test run started."
if [[ "$*" == *"--filter LOST"* ]]; then exit 0; fi
if [[ "$*" == *"--filter FAIL"* ]]; then
  echo "✘ Test run with 1 test in 1 suite failed after 0.001 seconds with 1 issue."
  exit 1
fi
echo "✔ Test run with 1 test in 1 suite passed after 0.001 seconds."
"""


def action_script():
    """Return the shell script of the one `run: |` step of the action."""
    text = (ACTION / "action.yml").read_text(encoding="utf-8")
    _, script = text.split("      run: |\n")
    return textwrap.dedent(script)


class ShardsTests(unittest.TestCase):
    def run_action(self, shards, expected, no_match="--filter NONE", **inputs):
        """Run the script with `shards`; return its result and the calls of `swift`."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "meet").mkdir()
            calls = root / "calls.txt"
            calls.touch()
            swift = root / "swift"
            swift.write_text(SWIFT, encoding="utf-8")
            swift.chmod(0o755)
            environment = {
                "PATH": folder + ":/usr/bin:/bin:/usr/sbin",
                "TMPDIR": folder,
                "LC_ALL": "en_US.UTF-8",
                "CALLS": str(calls),
                "MEET": str(root / "meet"),
                "SHARDS_EXPECTED": str(expected),
                "NO_MATCH": no_match,
                "SWIFT_TEST_SHARDS": shards,
                "GITHUB_ACTION_PATH": str(ACTION),
                **inputs,
            }
            result = subprocess.run(
                ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", action_script()],
                capture_output=True, text=True, env=environment, timeout=LIMIT,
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
        self.assertCountEqual(calls[1:], [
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

    def test_a_shard_that_lost_its_summary_fails(self):
        result, _ = self.run_action("LOST", expected=2)
        self.assertEqual(result.returncode, 1)
        self.assertIn("these shards of 2 failed: 1\n", result.stdout)

    def test_shards_with_a_filter_stop(self):
        result, calls = self.run_action("One", expected=2, SWIFT_TEST_FILTER="Two")
        self.assertEqual(result.returncode, 1)
        self.assertIn("shards cannot be combined with filter", result.stdout)
        self.assertEqual(calls, [])

    def test_blank_shards_run_one_process(self):
        result, calls = self.run_action(" \n", expected=1, SWIFT_TEST_FILTER="One")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["test --filter One"])


if __name__ == "__main__":
    unittest.main()
