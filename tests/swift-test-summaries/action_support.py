"""What the tests of .github/actions/swift-test share: the shell script of the action, a run of
it with a fake `swift`, and the event streams that the fake writes."""

import json
import pathlib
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

    ``folder`` holds the program and is the temporary folder of the script. Return the
    finished process."""
    program = pathlib.Path(folder, "swift")
    program.write_text(swift, encoding="utf-8")
    program.chmod(0o755)
    return subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", action_script()],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        env={
            "PATH": f"{folder}:/usr/bin:/bin:/usr/sbin",
            "TMPDIR": str(folder),
            "LC_ALL": "en_US.UTF-8",
            "GITHUB_ACTION_PATH": str(ACTION),
            "GITHUB_ACTIONS": "true",
            **environment,
        },
    )
