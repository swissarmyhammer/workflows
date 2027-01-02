"""What the tests of .github/actions/swift-test share: the shell script of the action, a run of
it with a fake `swift`, and the event streams that the fake writes."""

import json
import os
import pathlib
import re
import signal
import subprocess
import textwrap

HERE = pathlib.Path(__file__).resolve().parent
ACTION = HERE.parents[1] / ".github" / "actions" / "swift-test"
CHECK = ACTION / "check_swift_test_summaries.py"
FIXTURES = HERE / "fixtures"
# The test targets of the package of the fixtures.
TARGETS = ("SwiftOnlyTests", "MixedTests", "XCOnlyTests", "EmptyTests")
# The time limit of one run of the script, in seconds.
LIMIT = 30
# The options that the action gives to each `swift test` for its event stream: the path of the
# file, and the one version of the records that the check reads.
EVENT_STREAM = re.compile(r"--event-stream-output-path (\S+) --event-stream-version 6\.3 ?")
# Names that the script uses for its own values. A job can have them in its environment, and the
# script must not read them from there.
OTHER_VALUES = {"package_args": "other", "may_be_empty": "--may-be-empty", "check_status": "9"}


def fixture(name):
    """Return the text of the recorded file ``name``."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def processes(events):
    """Return the records of each test process in the text ``events``, each as one text. A
    process that ran writes the end of its run last."""
    parts = [[]]
    for line in events.splitlines(keepends=True):
        parts[-1].append(line)
        if json.loads(line)["payload"]["kind"] == "runEnded":
            parts.append([])
    return ["".join(part) for part in parts if part]


def without_last_process(events):
    """Return ``events`` without the process that wrote last."""
    return "".join(processes(events)[:-1])


def manifest(*test_targets):
    """Return the output of ``dump-package`` for a library and ``test_targets``."""
    targets = [{"name": "Probe", "type": "regular"}]
    targets += [{"name": name, "type": "test"} for name in test_targets]
    return json.dumps({"targets": targets})


def action_script():
    """Return the shell script of the one `run: |` step of the action."""
    text = (ACTION / "action.yml").read_text(encoding="utf-8")
    _, script = text.split("      run: |\n")
    return textwrap.dedent(script)


def run_action(folder, swift, **environment):
    """Run the script of the action with the text ``swift`` as the program `swift`.

    ``folder`` holds the program and is the temporary folder of the script. A Python that reads
    its environment finds a `json` there that fails, so the check must run isolated from the
    package under test. Return the finished process."""
    modules = pathlib.Path(folder, "modules")
    modules.mkdir()
    (modules / "json.py").write_text("raise ImportError('a module of the package under test')\n")
    program = pathlib.Path(folder, "swift")
    program.write_text(swift, encoding="utf-8")
    program.chmod(0o755)
    process = subprocess.Popen(
        ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", action_script()],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={
            "PATH": f"{folder}:/usr/bin:/bin:/usr/sbin",
            "TMPDIR": str(folder),
            "LC_ALL": "en_US.UTF-8",
            "GITHUB_ACTION_PATH": str(ACTION),
            "GITHUB_ACTIONS": "true",
            "PYTHONPATH": str(modules),
            **OTHER_VALUES,
            **environment,
        },
    )
    try:
        out, err = process.communicate(timeout=LIMIT)
    except subprocess.TimeoutExpired:
        # Each process of the script: one that stays would hold its output open.
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise
    return subprocess.CompletedProcess(process.args, process.returncode, out, err)
