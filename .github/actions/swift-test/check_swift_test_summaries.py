#!/usr/bin/env python3
"""Fail the results of a ``swift test`` in which a test failed, a run did not end, or a test
target did not run.

Neither the exit status nor the console of ``swift test`` can answer this:

- The exit status comes from the exit status of each test process. A test that calls
  ``exit(0)`` ends its run early, and the status stays 0.
- SwiftPM 6.4 reads the output of a test process in chunks of at most 4096 bytes, and drops a
  chunk that is not whole UTF-8 by itself. A read gives a full chunk only when SwiftPM reads
  late, as on a busy Mac; the cut can then fall inside a multi-byte character, and Swift Testing
  starts each line with one. So any line can be lost, a failure or a summary too.

Swift Testing: the check reads the event stream (``--event-stream-output-path``), one JSON
record on each line. Each test process writes its records to a file, and SwiftPM joins the
files, one process after the other, so the stream is whole when the console is cut. The default
build system has one process and one run for each test target, also for a target with no test
and for one that a ``--filter`` or a ``--skip`` leaves out; ``--build-system native`` has one
for the package. The ID of a test starts with the module of its target, so the records tell
which targets ran.

XCTest writes no event stream, so with ``--console`` the check reads its runs from the console:
each run that started has its summary, and each test target has its run. Only when a selection
holds no XCTest test does SwiftPM start no XCTest run. XCTest itself prints only ASCII, which
SwiftPM never drops. Only an XCTest test that prints other characters can lose a line of its
run, and the check then fails, because nothing else tells how that run ended.

This is the one copy of the check: the ``swift-test`` action runs it, and a script of a package
can run it too.

Usage: check_swift_test_summaries.py EVENTS [--manifest MANIFEST] [--selected] [--console LOG]
       [--may-be-empty]
"""

import argparse
import dataclasses
import json
import os
import pathlib
import re
import sys

NAME = "check_swift_test_summaries"
# The events that show that a test process reached a test.
TEST_EVENTS = ("testStarted", "testSkipped")
# The events that can hold the message of a failure.
FAILURE_EVENTS = ("issueRecorded", "runEnded")
# The symbol of the message of a failure. A known issue and a warning have other symbols.
FAILURE_SYMBOL = "fail"
# The most tests to name for a run that did not end: in a parallel run, many are open.
MOST_NAMED_TESTS = 10
# The lines XCTest prints when a run starts and when it ends, and the count of a run with a test.
XCTEST_STARTED = re.compile(r"Test Suite '(?:All|Selected) tests' started at ")
XCTEST_ENDED = re.compile(r"Test Suite '(?:All|Selected) tests' (?:passed|failed) at ")
XCTEST_EXECUTED = re.compile(r"\bExecuted [1-9]\d* tests?\b")
# The status the command exits with when it found a problem.
PROBLEM_STATUS = 1


@dataclasses.dataclass
class Findings:
    """What the check found: the ``problems``, each of which fails the results, and ``notes``
    for the person who reads the log."""

    problems: list[str] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)


class EventStream:
    """The results in the records of an event stream.

    ``problems`` has one message for each failure, each run that is not whole and each line that
    is no record. ``runs`` is the count of runs that started. ``planned`` are the modules that
    named a test, and ``ran`` the modules that reached one."""

    def __init__(self, lines):
        """Read each record of ``lines``."""
        self.problems = []
        self.runs = 0
        self.planned = set()
        self.ran = set()
        self._run_is_open = False
        self._functions = set()
        self._open_tests = {}
        for number, line in enumerate(lines, start=1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                self.problems.append(f"line {number} of the event stream is not a whole record")
                continue
            self._read(record)
        if self._run_is_open:
            self._report_open_run()

    def _read(self, record):
        """Read one ``record``: a test that a process will run, or an event."""
        payload = record["payload"]
        if record["kind"] == "test":
            self.planned.add(module(payload["id"]))
            if payload["kind"] == "function":
                self._functions.add(payload["id"])
        elif record["kind"] == "event":
            self._read_event(payload)

    def _read_event(self, event):
        """Read one ``event`` of a run or of a test."""
        kind = event["kind"]
        if kind == "runStarted":
            self._start_run()
        elif kind == "runEnded":
            self._end_run()
        elif kind in TEST_EVENTS:
            self.ran.add(module(event["testID"]))
        if kind == "testStarted":
            self._open_tests[event["testID"]] = None
        elif kind == "testEnded":
            self._open_tests.pop(event["testID"], None)
        if kind in FAILURE_EVENTS:
            self._report_failure(event)

    def _start_run(self):
        """Count a run, and report the run before it when that one is still open."""
        if self._run_is_open:
            self._report_open_run()
        self._run_is_open = True
        self._open_tests.clear()
        self.runs += 1

    def _end_run(self):
        """Close the run."""
        if not self._run_is_open:
            self.problems.append("a test run ended that did not start: the event stream is not whole")
        self._run_is_open = False

    def _report_open_run(self):
        """Report a run with no end, with the tests that can have stopped it."""
        tests = [test for test in self._open_tests if test in self._functions]
        names = ", ".join(tests[:MOST_NAMED_TESTS]) or "none"
        more = len(tests) - MOST_NAMED_TESTS
        if more > 0:
            names += f" and {more} more"
        self.problems.append(f"a test run did not end. Tests that started and did not end: {names}")

    def _report_failure(self, event):
        """Report ``event`` when it is the issue of a failed test or the end of a failed run."""
        for message in event["messages"]:
            if message["symbol"] == FAILURE_SYMBOL:
                test = f"{event['testID']}: " if "testID" in event else ""
                self.problems.append(test + message["text"])
                return


def module(test_id):
    """Return the module of the test with the ID ``test_id``."""
    return test_id.split(".", 1)[0]


def module_name(target):
    """Return the name of the module of ``target``, as SwiftPM makes it: an identifier."""
    return re.sub(r"^(?=\d)|\W", "_", target)


def check_targets(stream, targets, selected, findings):
    """Add to ``findings`` each of the test ``targets`` that did not run.

    A target with no test in ``stream`` is correct only when each target had its run: then it
    has none, or the run ``selected`` none of them. One run for more than one target is that of
    the native build system, and then each target needs a test in it; a selection cannot tell."""
    missing = [name for name in targets if module_name(name) not in stream.ran]
    count = f"{stream.runs} test runs started, {len(targets)} expected: one for each test target"
    if stream.runs == len(targets):
        if missing and not selected:
            findings.notes.append(f"no Swift Testing test in the test targets {', '.join(missing)}")
    elif selected:
        findings.problems.append(count)
        findings.problems.append(f"the test targets with no test in the results: {', '.join(missing) or 'none'}")
    elif missing or stream.runs > len(targets):
        findings.problems.append(count)
        findings.problems += [f"no test of the test target {name} ran" for name in missing]


def xctest_problems(console, expected_runs, selected):
    """Return one message for each fault of the XCTest runs in the text ``console``.

    ``expected_runs`` is the count of runs that must have started, or ``None`` for any count.
    With ``selected``, no run at all is correct too."""
    found = []
    run_is_open = False
    started = 0
    for number, line in enumerate(console.splitlines(), start=1):
        if XCTEST_STARTED.search(line):
            if run_is_open:
                found.append(f"XCTest: line {number}: a run started, and the run before it printed no summary")
            run_is_open = True
            started += 1
        elif XCTEST_ENDED.search(line):
            if not run_is_open:
                found.append(f"XCTest: line {number}: a summary of a run that did not start")
            run_is_open = False
    if run_is_open:
        found.append("XCTest: the last run printed no summary")
    no_xctest_selected = selected and started == 0
    if expected_runs is not None and started != expected_runs and not no_xctest_selected:
        found.append(f"XCTest: {started} runs started, {expected_runs} expected")
    return found


def check(lines, targets=None, console=None, selected=False, may_be_empty=False):
    """Return the ``Findings`` for the ``lines`` of an event stream.

    ``targets`` are the names of the test targets that must have a run, or ``None`` when they are
    not known. ``console`` is the output of ``swift test``, or ``None`` for a package with no
    XCTest test. ``selected`` tells that the run selected tests, so a target can have none.
    ``may_be_empty`` allows a run with no test."""
    stream = EventStream(lines)
    findings = Findings(problems=stream.problems)
    if targets is not None:
        check_targets(stream, targets, selected, findings)
    findings.problems += [
        f"the module {name} has tests, and none of them ran" for name in sorted(stream.planned - stream.ran)
    ]
    if console is not None:
        findings.problems += xctest_problems(console, None if targets is None else len(targets), selected)
    if not (may_be_empty or stream.ran or XCTEST_EXECUTED.search(console or "")):
        findings.problems.append("no test ran")
    return findings


def test_targets(manifest):
    """Return the names of the test targets in ``manifest``, the text that
    ``swift package dump-package`` prints."""
    return [target["name"] for target in json.loads(manifest)["targets"] if target["type"] == "test"]


def problem_line(message):
    """Return the line that tells of a problem: in a job of GitHub, an error annotation, which
    keeps a line end only as an escape."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return f"{NAME}: {message}"
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::error::{NAME}: {escaped}"


def read_text(path):
    """Return the text of the file ``path``, or ``None`` for no path."""
    return None if path is None else path.read_text(encoding="utf-8", errors="replace")


def main(arguments):
    """Check the results the command line names; return the exit status."""
    parser = argparse.ArgumentParser(description="Check the results of a swift test.")
    parser.add_argument("events", type=pathlib.Path, help="the event stream file of swift test")
    parser.add_argument(
        "--manifest", type=pathlib.Path, help="the output of dump-package: each test target in it must have its run"
    )
    parser.add_argument(
        "--selected", action="store_true", help="the run had a filter or a skip, so a test target can have no test"
    )
    parser.add_argument("--console", type=pathlib.Path, help="the output of swift test, to check XCTest too")
    parser.add_argument("--may-be-empty", action="store_true", help="allow a run with no test")
    options = parser.parse_args(arguments)
    targets = None if options.manifest is None else test_targets(read_text(options.manifest))
    console = read_text(options.console)
    try:
        # Only a newline ends a record: a string in it can hold another line separator.
        with open(options.events, encoding="utf-8", errors="replace", newline="\n") as events:
            findings = check(events, targets, console, options.selected, options.may_be_empty)
    except FileNotFoundError:
        findings = Findings(problems=[f"swift test wrote no event stream: {options.events} is missing"])
    for note in findings.notes:
        print(f"{NAME}: {note}")
    for message in findings.problems:
        print(problem_line(message), file=sys.stderr)
    return PROBLEM_STATUS if findings.problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
