#!/usr/bin/env python3
"""Print what failed in the Xcode result bundles of a folder, in a few lines.

A failed ``xcodebuild`` leg keeps its detail in ``.xcresult`` bundles. A job uploads them as an
artifact, but an upload can fail (the artifact storage of an account has a quota), and a
bundle needs Xcode to open. This command puts the part a person reads first into the job
log: for each bundle, the errors of the build, the counts of the tests, and each failed test
with its failure text.

It reads a bundle with ``xcrun xcresulttool get build-results`` and ``xcrun xcresulttool get
test-results summary`` (Xcode 16 and later), which print JSON. It is a help for the reader and
never the reason a job fails: a folder with no bundle, a bundle that cannot be read, and an
Xcode that has no such subcommand each give a note, and the exit status is always 0.

Usage: xcresult_summary.py FOLDER
"""

import json
import pathlib
import subprocess
import sys

# The lines of one failure text that are printed. An assertion can carry a whole diff or a
# view tree; the first lines say what failed, and the rest stays in the bundle.
FAILURE_TEXT_LINES = 12
# The seconds one `xcresulttool` call can take before the bundle is given up.
TOOL_TIMEOUT = 120


class Unreadable(Exception):
    """A bundle that ``xcresulttool`` did not turn into JSON; the text says why."""


def read_bundle(bundle, *subcommand):
    """Return the JSON object that ``xcresulttool get <subcommand>`` prints for ``bundle``."""
    command = ["xcrun", "xcresulttool", "get", *subcommand, "--path", str(bundle), "--compact"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=TOOL_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unreadable(str(error)) from error
    # The tool can exit 0 with only an error on stderr (a subcommand it does not have, a
    # bundle with no Info.plist), so the JSON decides, not the status.
    try:
        report = json.loads(done.stdout)
    except ValueError:
        report = None
    if not isinstance(report, dict):
        said = (done.stderr.strip() or done.stdout.strip()).splitlines()
        raise Unreadable(said[0] if said else f"no output, exit status {done.returncode}")
    return report


def clipped(text, indent):
    """Return ``text`` as indented lines, at most ``FAILURE_TEXT_LINES`` of them."""
    lines = [line.rstrip() for line in str(text).strip().splitlines() if line.strip()]
    shown = [indent + line for line in lines[:FAILURE_TEXT_LINES]]
    if len(lines) > FAILURE_TEXT_LINES:
        shown.append(f"{indent}... ({len(lines) - FAILURE_TEXT_LINES} more lines in the bundle)")
    return shown


def build_lines(build):
    """Return a line for each error in a ``build-results`` report; none for a clean build."""
    lines = []
    for error in build.get("errors") or []:
        where = error.get("targetName") or error.get("className") or "build"
        message = clipped(error.get("message") or error.get("issueType") or "no message", "      ")
        lines.append(f"  ERROR  {where}: {message[0].strip()}")
        lines += message[1:]
        if error.get("sourceURL"):
            lines.append(f"      at {error['sourceURL'].removeprefix('file://')}")
    return lines


def test_lines(tests):
    """Return the count line and the failed tests of a ``test-results summary`` report.

    A bundle of a build alone holds no test, and gives no line.
    """
    failures = tests.get("testFailures") or []
    total = tests.get("totalTestCount") or 0
    if not total and not failures:
        return []
    lines = [
        f"  {total} tests: {tests.get('passedTests', 0)} passed, {tests.get('failedTests', 0)} failed, "
        f"{tests.get('skippedTests', 0)} skipped, {tests.get('expectedFailures', 0)} expected failures"
    ]
    for failure in failures:
        name = failure.get("testIdentifierString") or failure.get("testName") or "a test with no name"
        lines.append(f"  FAILED {failure.get('targetName') or '?'}: {name}")
        lines += clipped(failure.get("failureText") or "no failure text", "      ")
    return lines


def bundle_lines(name, build, tests):
    """Return the summary of one bundle. ``build`` and ``tests`` are a report or an ``Unreadable``."""
    lines = [f"== {name}"]
    found = False
    for report, describe, what in ((build, build_lines, "build results"), (tests, test_lines, "test results")):
        if isinstance(report, Unreadable):
            lines.append(f"  note: no {what} read from this bundle: {report}")
            found = True
            continue
        described = describe(report)
        lines += described
        found = found or bool(described)
    if not found:
        lines.append("  no build error and no failed test in this bundle")
    return lines


def attempt(bundle, *subcommand):
    """Return the report of ``subcommand`` for ``bundle``, or the ``Unreadable`` that stopped it."""
    try:
        return read_bundle(bundle, *subcommand)
    except Unreadable as error:
        return error


def summary(folder):
    """Return the lines to print for the ``.xcresult`` bundles in ``folder``."""
    bundles = sorted(pathlib.Path(folder).glob("*.xcresult"))
    if not bundles:
        return [f"note: no .xcresult bundle in {folder}, so there is no result to summarize"]
    lines = []
    for bundle in bundles:
        lines += bundle_lines(bundle.name, attempt(bundle, "build-results"), attempt(bundle, "test-results", "summary"))
    return lines


def main(arguments):
    """Print the summary of the folder the command line names; always return 0."""
    if len(arguments) != 1:
        print(f"note: xcresult_summary.py takes one folder, and got {len(arguments)} arguments")
        return 0
    try:
        lines = summary(arguments[0])
    except Exception as error:  # A summary that broke must not turn into the failure of a job.
        lines = [f"note: the summary of the result bundles stopped: {type(error).__name__}: {error}"]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
