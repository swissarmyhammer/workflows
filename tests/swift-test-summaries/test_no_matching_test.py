#!/usr/bin/env python3
"""Tests of the check of .github/actions/swift-test/action.yml for a run that matched no test.

Run: python3 -I tests/swift-test-summaries/test_no_matching_test.py

Each test runs the shell script of the action with a `swift` that only prints a text and
exits 0. The line of a run with no test is the output of SwiftPM (Swift 6.4.4) for a
`--filter` that matches nothing.
"""

import pathlib
import subprocess
import tempfile
import textwrap
import unittest

ACTION = pathlib.Path(__file__).resolve().parents[2] / ".github" / "actions" / "swift-test"
NO_TEST = "Build complete! (8.80 sec)\nwarning: No matching test cases were run\n"
# A test of FoundationModelsLlamaCpp has the text of the warning in its argument.
TEXT_IN_A_TEST_NAME = """\
◇ Test run started.
◇ Test case passing 1 argument line → "if grep -q 'No matching test cases were run' "$log"; then" to "the script holds each required line" started.
✔ Test run with 1 test in 1 suite passed after 0.001 seconds.
"""


def action_script():
    """Return the shell script of the one `run: |` step of the action."""
    text = (ACTION / "action.yml").read_text(encoding="utf-8")
    _, script = text.split("      run: |\n")
    return textwrap.dedent(script)


class NoMatchingTestTests(unittest.TestCase):
    def run_action(self, output):
        """Run the script of the action with a `swift` that prints `output` and exits 0."""
        with tempfile.TemporaryDirectory() as folder:
            log = pathlib.Path(folder, "output.txt")
            log.write_text(output, encoding="utf-8")
            swift = pathlib.Path(folder, "swift")
            swift.write_text('#!/bin/sh\ncat "$SWIFT_OUTPUT"\n', encoding="utf-8")
            swift.chmod(0o755)
            environment = {
                "PATH": folder + ":/usr/bin:/bin:/usr/sbin",
                "TMPDIR": folder,
                "LC_ALL": "en_US.UTF-8",
                "SWIFT_OUTPUT": str(log),
                # With a selector, the action does not ask for the count of the test targets.
                "SWIFT_TEST_FILTER": "Some",
                "GITHUB_ACTION_PATH": str(ACTION),
            }
            return subprocess.run(
                ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", action_script()],
                capture_output=True, text=True, env=environment,
            )

    def test_a_run_with_no_test_fails(self):
        result = self.run_action(NO_TEST)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("matched no test case: this run measured nothing", result.stdout)

    def test_a_test_with_the_text_in_its_name_passes(self):
        result = self.run_action(TEXT_IN_A_TEST_NAME)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
