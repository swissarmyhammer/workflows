#!/usr/bin/env python3
"""Fail a ``swift test`` log in which a test run lost its summary line.

``swift test`` runs one XCTest process and one ``swiftpm-testing-helper`` (Swift Testing)
process for each test target. SwiftPM 6.4 reads the output of a process in chunks of at most
4096 bytes, and decodes each chunk by itself with ``String(bytes:encoding: .utf8)``. A chunk
that is not whole UTF-8 gives ``nil``, and SwiftPM drops it with no notice. A read gives a full
4096 bytes only when SwiftPM reads late, as on a runner under load; the cut can then fall
inside a multi-byte character, and Swift Testing starts each line with one. So the two chunks
at that cut are lost, with the summary line of a run, or a failure, when it was in them, and
the exit status of ``swift test`` stays 0.

This check reads the log, and for each test library it fails when a run that started has no
summary line, or when a summary line has no run that started. With ``--expected-runs N`` (the
count of test targets, for a run with no ``--filter`` and no ``--skip``), it also fails when
the count of runs of a library is not N. A loss that takes the end of one run and the start of
the next leaves the other runs paired, so only the expected count shows it. A selected run can
have no Swift Testing run at all: SwiftPM starts no Swift Testing process when the selectors
match only XCTest tests, so with no expected count, zero runs are correct.

EditorKit has the first form of this check in ``Scripts/check_test_summaries.py``.

Usage: check_swift_test_summaries.py LOG [--expected-runs N]
"""

import argparse
import re
import sys

# For each test library: its name, the line it prints when a run starts, and the summary line
# it prints when a run ends, passed or failed.
LIBRARIES = (
    (
        "Swift Testing",
        re.compile(r"Test run started\."),
        re.compile(r"Test run with \d+ tests?\b.*\b(?:passed|failed) after "),
    ),
    (
        "XCTest",
        re.compile(r"Test Suite '(?:All|Selected) tests' started at "),
        re.compile(r"Test Suite '(?:All|Selected) tests' (?:passed|failed) at "),
    ),
)
# The status the command exits with when the log lost a summary.
LOST_SUMMARY_STATUS = 1


def library_problems(lines, name, started_line, summary_line, expected_runs):
    """Return one message for each fault of the runs of one test library in ``lines``."""
    found = []
    open_run = False
    started = 0
    for number, line in enumerate(lines, start=1):
        if started_line.search(line):
            if open_run:
                found.append(f"{name}: line {number}: a run started before the run before it printed its summary")
            open_run = True
            started += 1
        elif summary_line.search(line):
            if not open_run:
                found.append(f"{name}: line {number}: a summary line with no run that started")
            open_run = False
    if open_run:
        found.append(f"{name}: end of log: the last run printed no summary")
    if expected_runs is not None and started != expected_runs:
        found.append(f"{name}: {started} runs started, {expected_runs} expected")
    return found


def problems(log, expected_runs=None):
    """Return one message for each fault of the runs in the text ``log``.

    ``expected_runs`` is the count of runs each test library must have in the log, or
    ``None`` for any count. An empty list means that each run started and printed its
    summary."""
    lines = log.splitlines()
    found = []
    for name, started_line, summary_line in LIBRARIES:
        found += library_problems(lines, name, started_line, summary_line, expected_runs)
    return found


def main(arguments):
    """Check the log the command line names; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("log", help="the output of swift test")
    parser.add_argument("--expected-runs", type=int, help="the count of runs the log must hold")
    options = parser.parse_args(arguments)
    with open(options.log, encoding="utf-8", errors="replace") as log:
        text = log.read()
    found = problems(text, options.expected_runs)
    for message in found:
        print(f"::error::check_swift_test_summaries: {message}", file=sys.stderr)
    if found:
        print(
            "::error::the swift test log lost the output of a test run (SwiftPM drops a chunk "
            "that splits a UTF-8 character); a failure in the lost part does not show",
            file=sys.stderr,
        )
        return LOST_SUMMARY_STATUS
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
