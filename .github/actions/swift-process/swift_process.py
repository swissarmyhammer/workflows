#!/usr/bin/env python3
"""Run a command so that no process of it outlives the step, and end what an earlier job left.

A `swift test` that hangs, in a run that GitHub then cancels, stayed alive on a self-hosted
runner: the runner signals only the process of the step, the shell of the step dies, and
`swift-test` with its `swiftpm-testing-helper` goes to pid 1, where the runner's own cleanup
does not look. One such pair lived three days with 98 GB and the SwiftPM lock of the `.build`
folder of its package, so each later job of that package on that runner failed to resolve.

This script has two commands.

``run -- COMMAND...`` starts the command in its own session, which is also its own process
group, and ends every process of it (SIGTERM, a grace time, then SIGKILL) when:

- the command reaches ``--limit-minutes``;
- the step is cancelled: GitHub sends SIGINT, then SIGTERM, to the process of the step, which
  must be this script (start it with ``exec``);
- the process that started this script is gone, which is what a step sees when its shell or
  the runner was killed;
- this script ends for any other reason, also when the command ended by itself.

A process that makes a session of its own leaves the group. So this script also reads the
process table at intervals, records each descendant of the command, and ends the recorded
ones that are still alive. It ends by process group id and by recorded process id, never by
name.

With ``--sample-after-minutes``, a command still running at that point is taken as hung: the
script records a `sample` of each test process of the command, prints each call graph, and
ends the command.

``sweep`` is for the start of a job, for the case where the ``run`` of an earlier job was
killed with SIGKILL and could end nothing. It finds each SwiftPM process (`swift-build`,
`swift-test`, `swift-package`, `swiftpm-testing-helper`) whose working directory or arguments
are inside the workspace of this job, and which this job did not start, prints it, and ends
it by process id. A process of another workspace on the same machine is never touched.

Usage:
  swift_process.py run [--limit-minutes N] [--tee FILE]
                       [--sample-after-minutes N] [--sample-folder DIR] -- COMMAND...
  swift_process.py sweep [--workspace PATH]
"""

import argparse
import collections
import contextlib
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

# The exit status of a command that reached its time limit, as timeout(1) gives it.
TIMED_OUT = 124
# How long the processes get to end after SIGTERM, before SIGKILL. A cancelled step has 10
# seconds from the first signal of the runner to its SIGKILL, so both signals must fit.
TERMINATE_GRACE_SECONDS = 5
# How often `run` looks at the time limits and at the process that started it.
TICK_SECONDS = 1
# How often `run` reads the process table to record the descendants of the command.
WALK_SECONDS = 5
# The signals that a cancelled step, or a closed terminal, sends.
CANCEL_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
# The processes that SwiftPM leaves behind, by the name of the executable.
SWIFTPM_NAMES = frozenset({"swift-build", "swift-test", "swift-package", "swiftpm-testing-helper"})
# The processes that run the tests, by the name of the executable.
TEST_PROCESS_NAMES = frozenset({"swiftpm-testing-helper", "xctest"})

Entry = collections.namedtuple("Entry", "pid ppid pgid started age")
Command = collections.namedtuple("Command", "name arguments")


def log(message):
    """Print ``message`` to the job log now. Standard output belongs to the command."""
    print(message, file=sys.stderr, flush=True)


def ps(columns):
    """Return the lines of ``ps`` for every process of the machine, with ``columns``."""
    result = subprocess.run(["ps", "-axo", columns], capture_output=True, text=True, timeout=60)
    return result.stdout.splitlines()


def processes():
    """Return the process table: an ``Entry`` for each process id.

    ``started`` is the start time as text. With the process id it names one process: a
    process id that the system gave to a new process has a new start time.
    """
    table = {}
    for line in ps("pid=,ppid=,pgid=,etime=,lstart="):
        fields = line.split(None, 4)
        if len(fields) == 5:
            pid, ppid, pgid, age, started = fields
            table[int(pid)] = Entry(int(pid), int(ppid), int(pgid), started.strip(), age)
    return table


def commands():
    """Return a ``Command`` for each process id: the name of its executable, and its command line.

    ``ps`` gives the executable (`comm`) and the command line (`args`) with spaces in each, so
    each is the last column of a call of its own.
    """
    paths = dict(line.split(None, 1) for line in ps("pid=,comm=") if len(line.split(None, 1)) == 2)
    table = {}
    for line in ps("pid=,args="):
        fields = line.split(None, 1)
        if len(fields) == 2:
            pid, arguments = fields
            table[int(pid)] = Command(os.path.basename(paths.get(pid, arguments.split()[0]).strip()), arguments)
    return table


def descendants(table, roots):
    """Return the process ids below ``roots`` in ``table``: children, their children, and so on."""
    children = collections.defaultdict(list)
    for entry in table.values():
        children[entry.ppid].append(entry.pid)
    found, queue = set(), list(roots)
    while queue:
        for child in children[queue.pop()]:
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def alive(pid):
    """Return True when a process with ``pid`` exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def send(pid, sign, group=False):
    """Send ``sign`` to the process ``pid``, or to its process group; a process that is gone is no error."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        (os.killpg if group else os.kill)(pid, sign)


class Group:
    """A command in its own session, with a record of every process that it started."""

    def __init__(self, command, env=None, cwd=None, capture=False):
        """Start ``command``. With ``capture``, its output is the pipe ``self.process.stdout``."""
        self.process = subprocess.Popen(
            command,
            env=env,
            cwd=cwd,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
            start_new_session=True,
        )
        # The session leader has its process id as the id of the process group.
        self.pgid = self.process.pid
        # Process id -> start time of each recorded descendant.
        self.members = {}

    def walk(self):
        """Read the process table, record each new descendant of the command, and return the table.

        A recorded process stays a root of the next walk, so what a process starts after it
        left the group is recorded too.
        """
        table = processes()
        self.members = {pid: started for pid, started in self.members.items() if pid in table and table[pid].started == started}
        found = descendants(table, {self.pgid, *self.members})
        found.update(pid for pid, entry in table.items() if entry.pgid == self.pgid)
        found.discard(self.pgid)
        for pid in found:
            self.members[pid] = table[pid].started
        return table

    def gone(self):
        """Return True when the command, its process group and each recorded process have ended."""
        if self.process.poll() is None or any(alive(pid) for pid in self.members):
            return False
        try:
            os.killpg(self.pgid, 0)
        except (ProcessLookupError, PermissionError):
            # No process is left in the group, or only one that has ended already.
            return True
        return False

    def end(self):
        """End every process of the command: SIGTERM, then SIGKILL after the grace time.

        The signals of a cancelled step wait until the end of this method. The runner sends
        two of them, and the second one must not stop the work that the first one started.
        """
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, CANCEL_SIGNALS)
        try:
            for sign in (signal.SIGTERM, signal.SIGKILL):
                # The last look: what the command started since the walk before.
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    self.walk()
                if self.gone():
                    break
                send(self.pgid, sign, group=True)
                for pid in self.members:
                    send(pid, sign)
                deadline = time.monotonic() + TERMINATE_GRACE_SECONDS
                while not self.gone() and time.monotonic() < deadline:
                    time.sleep(0.05)
            # Collect the exit status, so that no zombie stays.
            self.process.wait()
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def exit_status(returncode):
    """Return the exit status that a shell gives for ``returncode`` of ``subprocess``."""
    return returncode if returncode >= 0 else 128 - returncode


def copy_output(source, path):
    """Copy the bytes of the pipe ``source`` to standard output and to the file ``path``.

    Bytes, not text: a read can end in the middle of a UTF-8 character.
    """
    with open(path, "wb") as copy:
        while True:
            chunk = os.read(source.fileno(), 65536)
            if not chunk:
                break
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            copy.write(chunk)
            copy.flush()


def sample_tests(group, folder):
    """Record a `sample` of each test process of ``group`` into ``folder``, and print each call graph."""
    table, names = group.walk(), commands()
    tests = [pid for pid in sorted(group.members) if pid in names and names[pid].name in TEST_PROCESS_NAMES]
    if not tests or not shutil.which("sample"):
        log("no test process to sample; the processes of the command:")
        for pid in sorted({group.pgid, *group.members} & set(table) & set(names)):
            log(f"  pid {pid}, age {table[pid].age}: {names[pid].arguments}")
        return
    os.makedirs(folder, exist_ok=True)
    for pid in tests:
        file = pathlib.Path(folder) / f"{pid}.txt"
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["sample", str(pid), "5", "-file", str(file)], stdout=subprocess.DEVNULL, timeout=120)
        log(f"::group::Hung test process {pid} ({names[pid].name})")
        if file.exists():
            text = file.read_text(errors="replace")
            graph = re.search(r"^Call graph:.*?^Total number in stack[^\n]*", text, re.MULTILINE | re.DOTALL)
            log(graph.group(0) if graph else text)
        log("::endgroup::")


def run_group(command, limit_seconds=None, env=None, cwd=None, tee=None, sample_after_seconds=None, sample_folder=None, level="error"):
    """Run ``command`` in its own session, and return its exit status.

    No process of the command is alive when this function returns or raises: see ``Group``.
    It returns ``TIMED_OUT`` when the command reached ``limit_seconds`` or
    ``sample_after_seconds``, and the status of a hang-up when the process that started this
    one is gone. With ``tee``, the output of the command goes to standard output and to that
    file. ``level`` is how the job log shows a limit: ``error`` for a limit that fails the
    step, ``warning`` for a caller that continues.
    """
    title = " ".join(map(str, command))
    parent = os.getppid()
    started = time.monotonic()
    group = Group(command, env=env, cwd=cwd, capture=tee is not None)
    copier = None
    if tee is not None:
        copier = threading.Thread(target=copy_output, args=(group.process.stdout, tee), daemon=True)
        copier.start()
    try:
        next_walk = TICK_SECONDS
        while True:
            try:
                return exit_status(group.process.wait(timeout=TICK_SECONDS))
            except subprocess.TimeoutExpired:
                elapsed = time.monotonic() - started
            if os.getppid() != parent:
                log(f"::error::the process that started `{title}` is gone; ending the command")
                return 128 + signal.SIGHUP
            if sample_after_seconds and elapsed >= sample_after_seconds:
                sample_tests(group, sample_folder)
                log(f"::{level}::{title} still running after {sample_after_seconds / 60:g} minutes; sampled and ended its processes")
                return TIMED_OUT
            if limit_seconds and elapsed >= limit_seconds:
                log(f"::{level}::{title} reached its limit of {limit_seconds / 60:g} minutes; ending its processes")
                return TIMED_OUT
            if elapsed >= next_walk:
                next_walk = elapsed + WALK_SECONDS
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    group.walk()
    finally:
        group.end()
        if copier is not None:
            # The pipe closes when the last process of the command has ended.
            copier.join(timeout=TERMINATE_GRACE_SECONDS)


def interrupt(signal_number, _frame):
    """Turn the signal of a cancelled step into an exit, so that ``run_group`` ends its processes."""
    sys.exit(128 + signal_number)


def handle_cancel_signals():
    """Make each signal of a cancelled step an exit of this process, through ``finally``."""
    for signal_number in CANCEL_SIGNALS:
        signal.signal(signal_number, interrupt)


def run_command(arguments, _environ):
    """Run ``run``: the command, with its limits; return its exit status."""
    command = arguments.command[1:] if arguments.command[:1] == ["--"] else arguments.command
    if not command:
        log("::error::swift_process.py run: no command")
        return 2
    return run_group(
        command,
        limit_seconds=arguments.limit_minutes * 60,
        tee=arguments.tee,
        sample_after_seconds=arguments.sample_after_minutes * 60,
        sample_folder=arguments.sample_folder,
    )


def working_directories(pids):
    """Return the working directory of each process of ``pids`` that the system tells."""
    folders = {}
    if not pids:
        return folders
    if os.path.isdir("/proc/self"):
        for pid in pids:
            with contextlib.suppress(OSError):
                folders[pid] = os.readlink(f"/proc/{pid}/cwd")
        return folders
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        # `-F n`: a line `p<pid>` for each process, then a line `n<path>` for its directory.
        command = ["lsof", "-a", "-d", "cwd", "-F", "n", "-p", ",".join(map(str, pids))]
        pid = None
        for line in subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and pid is not None:
                folders[pid] = line[1:]
    return folders


def inside(path, workspace):
    """Return True when ``path`` is ``workspace`` or is below it."""
    return path == workspace or path.startswith(workspace.rstrip("/") + "/")


def names_path_inside(arguments, workspace):
    """Return True when the command line ``arguments`` has a path that is inside ``workspace``.

    The path must start an argument or follow `=`, and the name of the workspace must end
    there: `/work/App-2/x` is not inside `/work/App`.
    """
    return re.search(r"(?:^|[\s=:'\"])" + re.escape(workspace.rstrip("/")) + r"(?:$|[/\s'\"])", arguments) is not None


def own_job(table):
    """Return the process ids of this job: the top process above this one, and all below it.

    A process that an earlier job left has pid 1 as its parent, so it is never in this set.
    """
    top = os.getpid()
    while top in table and table[top].ppid > 1:
        top = table[top].ppid
    return {top, *descendants(table, {top})}


def stale_processes(workspace):
    """Return {process id: (Entry, Command)} of each SwiftPM process of an earlier job in ``workspace``."""
    table, names = processes(), commands()
    ours = own_job(table)
    candidates = [pid for pid in table if pid not in ours and pid in names and names[pid].name in SWIFTPM_NAMES]
    spellings = {workspace, os.path.realpath(workspace)}
    folders = working_directories(candidates)
    stale = {}
    for pid in candidates:
        folder = folders.get(pid)
        in_folder = folder is not None and any(inside(os.path.realpath(folder), spelling) for spelling in spellings)
        if in_folder or any(names_path_inside(names[pid].arguments, spelling) for spelling in spellings):
            stale[pid] = (table[pid], names[pid])
    return stale


def sweep_command(arguments, environ):
    """Run ``sweep``. It always succeeds: the job that follows shows what a process still holds."""
    workspace = arguments.workspace or environ.get("GITHUB_WORKSPACE")
    if not workspace:
        log("::warning::no workspace to look in: GITHUB_WORKSPACE is not set")
        return 0
    found = stale_processes(workspace)
    if not found:
        log(f"no SwiftPM process of an earlier job in {workspace}")
        return 0
    for pid, (entry, command) in sorted(found.items()):
        log(f"::warning::a process of an earlier job is still running in {workspace}: pid {pid}, age {entry.age}: {command.arguments}")
    for sign in (signal.SIGTERM, signal.SIGKILL):
        # Look again before each signal: the same process, not a new one with its process id.
        table, names = processes(), commands()
        left = [
            pid
            for pid, (entry, command) in found.items()
            if pid in table and table[pid].started == entry.started and pid in names and names[pid].name == command.name
        ]
        if not left:
            break
        for pid in left:
            log(f"ending pid {pid} with {sign.name}")
            send(pid, sign)
        deadline = time.monotonic() + TERMINATE_GRACE_SECONDS
        while any(alive(pid) for pid in left) and time.monotonic() < deadline:
            time.sleep(0.05)
    for pid in sorted(pid for pid in found if alive(pid)):
        log(f"::warning::pid {pid} did not end")
    return 0


def main(argv, environ):
    """Parse ``argv`` and run the command; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    subcommands = parser.add_subparsers(dest="subcommand", required=True)
    run = subcommands.add_parser("run", help="run a command, and end every process of it with the step")
    run.add_argument("--limit-minutes", type=float, default=0, help="time limit of the command; 0 is no limit")
    run.add_argument("--tee", default=None, metavar="FILE", help="also write the output of the command to this file")
    run.add_argument("--sample-after-minutes", type=float, default=0, help="take the command as hung after this time; 0 is never")
    run.add_argument("--sample-folder", default="test-hang-samples", metavar="DIR", help="where the samples of a hung command go")
    run.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND...")
    run.set_defaults(run=run_command)
    sweep = subcommands.add_parser("sweep", help="end the SwiftPM processes that an earlier job left in the workspace")
    sweep.add_argument("--workspace", default="", help="the workspace of the job; the default is $GITHUB_WORKSPACE")
    sweep.set_defaults(run=sweep_command)
    arguments = parser.parse_args(argv)
    handle_cancel_signals()
    return arguments.run(arguments, environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
