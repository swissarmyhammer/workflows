#!/usr/bin/env python3
"""Tests of .github/actions/xcresult-summary/xcresult_summary.py.

Run: python3 -I tests/xcresult-summary/test_xcresult_summary.py

The reports are cut from the output of `xcrun xcresulttool get build-results` and `xcrun
xcresulttool get test-results summary` of Xcode 27.2 (xcresulttool 25407). The tests of the
command line put a fake `xcrun` first on the PATH, so they need no Xcode and no bundle.
"""

import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SUMMARY = HERE.parent.parent / ".github" / "actions" / "xcresult-summary" / "xcresult_summary.py"

# Write no __pycache__ beside the command, in this repository or in a runner's copy of the action.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("xcresult_summary", SUMMARY)
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)

CLEAN_BUILD = {"status": "succeeded", "errorCount": 0, "errors": [], "warnings": []}
FAILED_BUILD = {
    "status": "failed",
    "errorCount": 1,
    "errors": [
        {
            "issueType": "Swift Compiler Error",
            "message": "Cannot find 'boardView' in scope",
            "targetName": "BoardApp",
            "sourceURL": "file:///work/Examples/BoardApp/ContentView.swift#EndingLineNumber=12",
        }
    ],
}
NO_TESTS = {"result": "unknown", "totalTestCount": 0, "failedTests": 0, "testFailures": []}
FAILED_TESTS = {
    "result": "Failed",
    "totalTestCount": 15,
    "passedTests": 13,
    "failedTests": 2,
    "skippedTests": 0,
    "expectedFailures": 0,
    "testFailures": [
        {
            "failureText": "XCTAssertTrue failed",
            "targetName": "BoardAppUITests",
            "testIdentifierString": "BoardUITests/testDragMovesTheCard()",
            "testName": "testDragMovesTheCard()",
        },
        {
            "failureText": "\n".join(f"line {number}" for number in range(1, 31)),
            "targetName": "BoardAppUITests",
            "testName": "a card opens on a double click",
        },
    ],
}

# A stand-in for `xcrun`: it prints the file that FAKE_XCRUN_OUTPUT names, as `xcresulttool` would.
FAKE_XCRUN = '#!/bin/sh\nif [ -n "$FAKE_XCRUN_OUTPUT" ]; then cat "$FAKE_XCRUN_OUTPUT"; else echo "Error: Unknown option \'--path\'" >&2; fi\n'


class LinesTests(unittest.TestCase):
    def test_failed_tests_give_the_counts_and_each_failure(self):
        lines = summary.bundle_lines("BoardApp-test.xcresult", CLEAN_BUILD, FAILED_TESTS)
        self.assertEqual(
            lines[:4],
            [
                "== BoardApp-test.xcresult",
                "  15 tests: 13 passed, 2 failed, 0 skipped, 0 expected failures",
                "  FAILED BoardAppUITests: BoardUITests/testDragMovesTheCard()",
                "      XCTAssertTrue failed",
            ],
        )

    def test_a_failure_with_no_identifier_shows_its_name(self):
        lines = summary.test_lines(FAILED_TESTS)
        self.assertIn("  FAILED BoardAppUITests: a card opens on a double click", lines)

    def test_a_long_failure_text_is_clipped_with_the_count_of_the_rest(self):
        lines = summary.test_lines(FAILED_TESTS)
        self.assertIn("      line 12", lines)
        self.assertNotIn("      line 13", lines)
        self.assertEqual(lines[-1], "      ... (18 more lines in the bundle)")

    def test_a_build_error_shows_the_target_the_message_and_the_place(self):
        self.assertEqual(
            summary.bundle_lines("BoardApp-build.xcresult", FAILED_BUILD, NO_TESTS),
            [
                "== BoardApp-build.xcresult",
                "  ERROR  BoardApp: Cannot find 'boardView' in scope",
                "      at /work/Examples/BoardApp/ContentView.swift#EndingLineNumber=12",
            ],
        )

    def test_a_bundle_with_nothing_wrong_says_so(self):
        self.assertEqual(
            summary.bundle_lines("BoardApp-build.xcresult", CLEAN_BUILD, NO_TESTS),
            ["== BoardApp-build.xcresult", "  no build error and no failed test in this bundle"],
        )

    def test_a_report_that_was_not_read_gives_a_note_and_keeps_the_other(self):
        lines = summary.bundle_lines("BoardApp-test.xcresult", summary.Unreadable("Error: no root"), FAILED_TESTS)
        self.assertEqual(lines[1], "  note: no build results read from this bundle: Error: no root")
        self.assertIn("  FAILED BoardAppUITests: BoardUITests/testDragMovesTheCard()", lines)


class CommandLineTests(unittest.TestCase):
    def run_summary(self, folder, output=None):
        """Run the command on ``folder`` with a fake ``xcrun`` that prints the file ``output``."""
        with tempfile.TemporaryDirectory() as tools:
            fake = pathlib.Path(tools) / "xcrun"
            fake.write_text(FAKE_XCRUN, encoding="utf-8")
            fake.chmod(0o755)
            environment = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
            environment.pop("FAKE_XCRUN_OUTPUT", None)
            if output:
                environment["FAKE_XCRUN_OUTPUT"] = str(output)
            return subprocess.run(
                [sys.executable, "-I", str(SUMMARY), str(folder)],
                capture_output=True, text=True, env=environment, check=False,
            )

    def test_a_folder_with_no_bundle_prints_a_note_and_exits_0(self):
        with tempfile.TemporaryDirectory() as folder:
            result = self.run_summary(folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("note: no .xcresult bundle in", result.stdout)

    def test_a_folder_that_is_not_there_prints_a_note_and_exits_0(self):
        result = self.run_summary("/no/such/folder")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("note: no .xcresult bundle in /no/such/folder", result.stdout)

    def test_a_subcommand_the_tool_does_not_have_prints_a_note_and_exits_0(self):
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / "BoardApp-test.xcresult").mkdir()
            result = self.run_summary(folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("note: no test results read from this bundle: Error: Unknown option '--path'", result.stdout)

    def test_a_bundle_prints_what_the_tool_reports(self):
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / "BoardApp-test.xcresult").mkdir()
            report = pathlib.Path(folder) / "report.json"
            report.write_text(summary.json.dumps(FAILED_TESTS), encoding="utf-8")
            result = self.run_summary(folder, report)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("== BoardApp-test.xcresult", result.stdout)
        self.assertIn("  FAILED BoardAppUITests: BoardUITests/testDragMovesTheCard()", result.stdout)


if __name__ == "__main__":
    unittest.main()
