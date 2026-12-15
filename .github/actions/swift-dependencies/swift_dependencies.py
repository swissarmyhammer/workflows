#!/usr/bin/env python3
"""Get the dependencies of a Swift package fast, and within a time limit.

SwiftPM gets a dependency with git, and gets the submodules of a dependency with ``git
submodule update --init --recursive`` in each new checkout. Each build tree of each package
thus clones each submodule again from the network. For llama.cpp that is 540 MB, which a
runner received at 230 KB each second: 40 minutes for each new tree. That transfer is slow,
not stopped, so ``GIT_HTTP_LOW_SPEED_LIMIT`` does not end it.

This script has two commands.

``mirror URL...`` keeps one bare copy of each repository on the runner, outside every work
tree, and tells git to read that copy in place of the URL: it appends ``url.<copy>.insteadOf``
and ``protocol.file.allow=always`` to the ``GIT_CONFIG_*`` variables in ``$GITHUB_ENV``, so each
later step of the job uses the copy. A clone from a local path links the object files, so a
submodule clone takes seconds and adds no disk use. The remote URL in the config of the
clone stays the network URL.

- The first job on a runner makes the copy. It looks for a clone of the same URL that a
  build tree of the runner already has, copies that, and fetches only what is new. With no
  such clone, it clones from the network.
- Each later job fetches what is new. A fetch that fails leaves the copy as it was, and the
  job continues: the copy is correct, only possibly old.
- Two jobs on one machine can run at the same moment. A file lock (``flock``, which the
  kernel releases when its process ends) lets one job at a time change a copy, and a new copy
  comes into place with one rename, so no job reads a part of a copy.
- A copy that cannot be made is not used. The job then gets the repository from the network,
  as it did before.

``resolve`` runs ``swift package resolve`` with a time limit, and one more time when the
first attempt fails or reaches the limit. The second attempt starts with no dependency state
in ``.build``, because a clone that was killed leaves a checkout that SwiftPM cannot use.

Each git and swift process runs in its own process group. A limit ends that group, and no
other process.

Usage:
  swift_dependencies.py mirror URL...
  swift_dependencies.py resolve [--package-path PATH] [--attempt-minutes N]
"""

import argparse
import contextlib
import fcntl
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time

# The exit status of a command that reached its time limit, as timeout(1) gives it.
TIMED_OUT = 124
# How long a process group gets to end after SIGTERM, before SIGKILL.
TERMINATE_GRACE_SECONDS = 10
# The time limit of a fetch of what is new into a copy that exists.
REFRESH_SECONDS = 5 * 60
# The time limit to make a copy, and to wait for another job that makes it. The slowest
# measured network clone of llama.cpp took 40 minutes.
CREATE_SECONDS = 60 * 60
# A copy that a job fetched into this short a time ago is not fetched into again: the unit
# job and the integration job of one run both prepare the copies.
FRESH_SECONDS = 10 * 60
# Where a submodule clone stands below the work folder of a runner, for a root package and
# for a nested package: <repository>/<repository>[/<nested>]/.build/checkouts/<dependency>.
SEED_PATTERNS = (
    "*/*/.build/checkouts/*/.git/modules",
    "*/*/*/.build/checkouts/*/.git/modules",
)
BRANCHES_AND_TAGS = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")


def log(message):
    """Print ``message`` to the job log now, in order with the output of the child processes."""
    print(message, flush=True)


def run_bounded(command, limit_seconds, env=None, cwd=None):
    """Run ``command`` in its own process group, and return its exit status.

    When the command is still running after ``limit_seconds``, end its process group and
    return ``TIMED_OUT``. The group also ends when this process is interrupted, so a step that
    GitHub cancels leaves no child behind.
    """
    process = subprocess.Popen(command, env=env, cwd=cwd, start_new_session=True)
    try:
        return process.wait(timeout=limit_seconds)
    except subprocess.TimeoutExpired:
        log(f"::warning::{' '.join(map(str, command))} reached its limit of {limit_seconds} s")
        return TIMED_OUT
    finally:
        end_group(process)


def end_group(process):
    """End the process group of ``process``: SIGTERM, then SIGKILL after the grace time."""
    for sign in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sign)
        except (ProcessLookupError, PermissionError):
            # No process is left in the group, or only one that has ended already.
            break
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=TERMINATE_GRACE_SECONDS)
    # Collect the exit status, so that no zombie stays.
    process.wait()


def config_pairs(environ):
    """Return the git config (key, value) pairs that ``GIT_CONFIG_COUNT`` in ``environ`` gives."""
    count = int(environ.get("GIT_CONFIG_COUNT") or 0)
    return [(environ[f"GIT_CONFIG_KEY_{i}"], environ[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)]


def without_config(environ):
    """Return ``environ`` with no ``GIT_CONFIG_*`` pair.

    The git that fetches into a copy must read the network. The ``insteadOf`` of an earlier
    step of the same job would make it read the copy itself.
    """
    return {name: value for name, value in environ.items() if not re.match(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)$", name)}


def url_prefix(url):
    """Return ``url`` with no ``.git`` suffix: the prefix that matches both spellings of it."""
    return url[: -len(".git")] if url.endswith(".git") else url


def mirror_path(root, url):
    """Return the folder of the copy of ``url`` below ``root``: ``<root>/<host>/<path>.git``."""
    relative = re.sub(r"^[a-z+]+://", "", url_prefix(url)).strip("/")
    return pathlib.Path(root) / (relative + ".git")


@contextlib.contextmanager
def locked(path, limit_seconds):
    """Hold the file lock at ``path``; raise ``TimeoutError`` when another process keeps it."""
    deadline = time.monotonic() + limit_seconds
    with open(path, "w") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"another job held {path} for {limit_seconds} s")
                time.sleep(1)
        yield


def git_output(arguments, env):
    """Return the standard output of ``git <arguments>``, or ``None`` when git fails.

    For a short question only: the answer has the time limit of a refresh.
    """
    try:
        result = subprocess.run(["git", *arguments], env=env, capture_output=True, text=True, timeout=REFRESH_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def seeds(work_root, url, env):
    """Yield each submodule clone of ``url`` below ``work_root`` that has a checked-out commit.

    A clone that another job is making now has no commit yet, and is not a seed.
    """
    for pattern in SEED_PATTERNS:
        for modules in sorted(pathlib.Path(work_root).glob(pattern)):
            for config in sorted(modules.rglob("config")):
                git_dir = config.parent
                if not (git_dir / "objects").is_dir():
                    continue
                origin = git_output(["--git-dir", str(git_dir), "config", "remote.origin.url"], env)
                if origin is None or url_prefix(origin) != url_prefix(url):
                    continue
                if git_output(["--git-dir", str(git_dir), "rev-parse", "--verify", "--quiet", "HEAD"], env):
                    yield git_dir


def fetch(mirror, url, limit_seconds, env):
    """Fetch the branches and the tags of ``url`` into ``mirror``; return True on success."""
    command = ["git", "--git-dir", str(mirror), "fetch", "--prune", "--no-auto-gc", url, *BRANCHES_AND_TAGS]
    return run_bounded(command, limit_seconds, env=env) == 0


def create(mirror, url, work_root, env):
    """Make the copy of ``url`` at ``mirror``; return a text that says how, or ``None``.

    The copy is made beside its final place and renamed into it, so that a job which reads
    ``mirror`` sees either no copy or a whole one. The caller holds the lock of ``mirror``.
    """
    for leftover in mirror.parent.glob(mirror.name + ".partial-*"):
        shutil.rmtree(leftover, ignore_errors=True)
    partial = mirror.with_name(f"{mirror.name}.partial-{os.getpid()}")
    how = None
    for seed in seeds(work_root, url, env) if work_root else ():
        # A seed gives the objects, and the fetch that follows gives each branch and tag.
        if run_bounded(["git", "clone", "--quiet", "--bare", str(seed), str(partial)], REFRESH_SECONDS, env=env) == 0:
            # The copy belongs to no build tree: the fetch below names the URL itself.
            git_output(["--git-dir", str(partial), "remote", "remove", "origin"], env)
            how = f"copied from {seed}"
            break
        shutil.rmtree(partial, ignore_errors=True)
    if how is None:
        if run_bounded(["git", "init", "--quiet", "--bare", str(partial)], REFRESH_SECONDS, env=env) != 0:
            return None
        how = "cloned from the network"
    if not fetch(partial, url, CREATE_SECONDS, env):
        shutil.rmtree(partial, ignore_errors=True)
        return None
    point_head_at_default_branch(partial, url, env)
    os.rename(partial, mirror)
    return how


def point_head_at_default_branch(mirror, url, env):
    """Set HEAD of ``mirror`` to the default branch of ``url``, as a clone of the URL has it.

    A copy from a seed has the commit of the seed as HEAD, and a new copy has a branch that
    can be absent. A clone works with both, so a failure here changes nothing.
    """
    answer = git_output(["ls-remote", "--symref", url, "HEAD"], env) or ""
    match = re.search(r"^ref: (refs/heads/\S+)\tHEAD$", answer, re.MULTILINE)
    if match:
        git_output(["--git-dir", str(mirror), "symbolic-ref", "HEAD", match.group(1)], env)


def prepare(url, root, work_root, env):
    """Make or refresh the copy of ``url``; return its folder, or ``None`` when there is no copy."""
    mirror = mirror_path(root, url)
    mirror.parent.mkdir(parents=True, exist_ok=True)
    refreshed = mirror.with_name(mirror.name + ".refreshed")
    started = time.monotonic()
    try:
        with locked(mirror.with_name(mirror.name + ".lock"), CREATE_SECONDS):
            if not mirror.is_dir():
                how = create(mirror, url, work_root, env)
                if how is None:
                    log(f"::warning::no local copy of {url} could be made; git reads the network")
                    return None
                state = how
            elif refreshed.exists() and time.time() - refreshed.stat().st_mtime < FRESH_SECONDS:
                state = "fetched a short time ago"
            elif fetch(mirror, url, REFRESH_SECONDS, env):
                state = "fetched what is new"
            else:
                log(f"::warning::the fetch into the local copy of {url} failed; the copy stays as it was")
                state = "not refreshed"
            if state != "not refreshed":
                refreshed.touch()
    except TimeoutError as error:
        if not mirror.is_dir():
            log(f"::warning::{error}; git reads {url} from the network")
            return None
        state = "not refreshed, another job holds the lock"
    log(f"local copy of {url}: {mirror} ({state}, {time.monotonic() - started:.1f} s)")
    return mirror


def export(mirrors, environ, github_env):
    """Append to ``github_env`` the ``GIT_CONFIG_*`` variables that send each URL to its copy.

    ``mirrors`` maps a URL to the folder of its copy. The pairs that ``environ`` has stay,
    and a pair with a key of this script is replaced, so a second call in one job adds nothing.
    """
    ours = {"protocol.file.allow": "always"}
    for url, mirror in mirrors.items():
        # The key is the copy with no `.git`, the value the URL with no `.git`: git replaces
        # the prefix, so `<url>.git` becomes `<copy>.git` and `<url>` becomes `<copy>`, which
        # git reads as `<copy>.git`.
        ours[f"url.{url_prefix(str(mirror))}.insteadOf"] = url_prefix(url)
    pairs = [(key, value) for key, value in config_pairs(environ) if key not in ours] + list(ours.items())
    lines = [f"GIT_CONFIG_COUNT={len(pairs)}"]
    for index, (key, value) in enumerate(pairs):
        lines += [f"GIT_CONFIG_KEY_{index}={key}", f"GIT_CONFIG_VALUE_{index}={value}"]
    with open(github_env, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def mirror_command(arguments, environ):
    """Run ``mirror URL...``. It always succeeds: a copy is an aid, not a requirement."""
    root = environ.get("GIT_MIRROR_ROOT") or os.path.expanduser("~/Library/Caches/swissarmyhammer-ci/git-mirrors")
    # RUNNER_WORKSPACE is <work folder>/<repository>; each job of the runner has a folder there.
    workspace = environ.get("RUNNER_WORKSPACE")
    work_root = pathlib.Path(workspace).parent if workspace else None
    env = without_config(environ)
    mirrors = {}
    for url in arguments.urls:
        mirror = prepare(url, root, work_root, env)
        if mirror is not None:
            mirrors[url] = mirror
    if mirrors and environ.get("GITHUB_ENV"):
        export(mirrors, environ, environ["GITHUB_ENV"])
    return 0


def resolve_command(arguments, environ):
    """Run ``resolve``: ``swift package resolve``, at most two times, each with the time limit."""
    package = pathlib.Path(arguments.package_path or ".")
    command = ["swift", "package", "resolve"]
    if arguments.package_path:
        command += ["--package-path", arguments.package_path]
    for key, value in config_pairs(environ):
        if key.endswith(".insteadOf"):
            log(f"git reads {value} from {key[len('url.'):-len('.insteadOf')]}")
    limit_seconds = int(arguments.attempt_minutes * 60)
    for attempt in (1, 2):
        started = time.monotonic()
        status = run_bounded(command, limit_seconds, env=environ)
        log(f"{' '.join(command)}: attempt {attempt} took {time.monotonic() - started:.0f} s, exit status {status}")
        if status == 0:
            return 0
        if attempt == 1:
            log("::warning::the dependencies did not resolve; one more attempt, from no dependency state")
            for name in ("checkouts", "repositories", "workspace-state.json"):
                state = package / ".build" / name
                if state.is_dir():
                    shutil.rmtree(state, ignore_errors=True)
                else:
                    state.unlink(missing_ok=True)
    log(f"::error::{' '.join(command)} failed two times")
    return 1


def interrupt(signal_number, _frame):
    """Turn the signal of a cancelled step into an exit, so that ``run_bounded`` ends its process group."""
    sys.exit(128 + signal_number)


def main(argv, environ):
    """Parse ``argv`` and run the command; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    mirror = commands.add_parser("mirror", help="keep a local copy of each repository, and send git to it")
    mirror.add_argument("urls", nargs="*", metavar="URL")
    mirror.set_defaults(run=mirror_command)
    resolve = commands.add_parser("resolve", help="run `swift package resolve` with a time limit and one retry")
    resolve.add_argument("--package-path", default="")
    resolve.add_argument("--attempt-minutes", type=float, default=10)
    resolve.set_defaults(run=resolve_command)
    arguments = parser.parse_args(argv)
    for signal_number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signal_number, interrupt)
    return arguments.run(arguments, environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
