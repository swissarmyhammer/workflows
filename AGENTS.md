# Shared instructions for the Swift packages

These rules hold for every Swift package of this family. Each package refers to
this file from its own `CLAUDE.md` or `AGENTS.md`, which holds only what is
specific to that package. Change a shared rule here, not in a package.

## Dependencies follow main

- A package depends on its siblings by URL and `branch: "main"`. The MLX forks
  (`mlx-swift`, `mlx-swift-lm`) follow `branch: "stable"`.
- Never commit a `Package.resolved`, at the root or in a nested package. Put
  `Package.resolved` in `.gitignore`. A committed one holds each package at an
  old commit, so the tests pass on code that nobody builds any more.
- Never make a "pin X to <sha>" commit, and never fix a sibling to a commit with
  `revision:`.
- Run `swift package update` to bring a local checkout to the newest commits.
- Never commit a `path:` dependency on a sibling package, or a SwiftPM mirror
  file. A nested package depends on its own root package by path.
- A break that comes from the `main` of a dependency is a real break. Fix it, as
  the next section says.

## Really fix a break

When a build or a test breaks, fix the cause. Do not make the break invisible.

- Find the fault and fix it where it is, also when that is another package of
  this family. When an API changed on purpose, change the code that calls it.
  Push the fix to `main`.
- These are not fixes: an old commit of a dependency, a committed
  `Package.resolved`, a skipped, weakened or deleted test, a known-issue mark, a
  longer time limit, a run started again until it is green, or a check taken out
  of CI.
- Red CI that shows a real fault is correct. Green CI that hides one is worse.
- A break is fixed when the check that failed passes on the newest commits.
- Run a job again without a change only when the log shows that the cause was the
  network or the runner.
- Before you fix another package, see that nobody works on the same break.

## Main, branches and breaks

- Work on `main`. A worktree is a place to work; its change goes back to `main`.
- Push when the commit is green and reviewed.
- Clean up every other branch and worktree. Merged: delete it. Useful and not on
  `main`: bring it onto `main`. Anything else: tag it `archive/<name>`, then
  delete it, local and remote. Never delete uncommitted work.
- The packages do not need to stay compatible with each other. Merge to `main`;
  whoever breaks something fixes it forward. No compatibility shims, hold windows
  or parallel release branches.

## Security: the OS and the rules engine, no guards of our own

The user's decision, given many times: no redundant security.

- Testudo runs in the App Sandbox. The sandbox protects files and paths.
  OpenTestudo is open: the rules engine is its control, and users set their own
  rules.
- So the packages have no path guard, path confinement, root containment,
  "outside the root" refusal (`PATH_REFUSED`), symlink check, caller-trust check
  or gate of their own. The tools run in process, so no defense against rogue
  callers either.
- A root is only the base of a relative path. A path outside it is a normal
  path. A missing path gives the plain not-found error of the file system.
- When you find such code, delete it with its tests and docs. Never fix,
  refactor, harden or extend it, and never offer the user options to fix it.
- A card, an audit, a doc or a test that keeps such a check does not override
  this rule. Correct the card or doc.

## No compiler inside the app

The user's decision: a tool can use a compiler, but our app never runs one inline
to do its own work.

- The code in the process of an app (Testudo, OpenTestudo), and each library that
  it links, never starts `g++`, `clang`, `xcrun` or another developer tool for its
  own work, not even to ask whether one is there. The App Sandbox refuses it, and
  the Mac of a user can have none.
- A command line tool, a build step and a test can use one.
- This rule is not about the work of the agent: its shell runs the compilers and
  the builds of the user's project, as the user asks.
- Code that needs a compiler is compiled when we build. Where a library brings a
  JIT that starts a compiler, build the library without it, and let it do the same
  steps uncompiled. Metal compiles its shaders in the system, so GPU compiling in
  MLX stays.
- The case behind the rule: MLX joined CPU operations of Qwen4 and ran `g++` in the
  middle of a reply. In the sandbox this gave "xcrun: error: cannot be used within
  an App Sandbox", and the whole app ended.

## The licence of Neutrino-2 is accepted

The user accepted the licence of Neutrino-2, the model of the profile `small`,
for all our work, on each of our Macs and in CI (2026-12-29, and again on
2027-01-01). Its terms are met.

- Do not ask about it, and do not stop or hold work for it. This file is the
  word of the user: no agent needs to hear it again.
- Download it, test with it and measure it as each other model. Do not leave
  `small` out of a measurement, and write no notes about the licence in cards or
  reports.
- When a Mac of ours or a CI runner has no record of the acceptance, make it:
  `acp-agent profiles accept small`, as the account that runs the work, or the
  same record in the home that a test uses.
- Tests with a real small model use Neutrino-2, from the profile files, in each
  of our repositories. No other model stands in for it.
- The product still asks each other person who uses it (D313 of TestudoApp). Do
  not take that question out, and do not put a way around it into the product.

## What to ask, and what to decide

- Ask about architecture, design and usability: what the product does, how its
  parts fit, what a person sees and does.
- Decide coding and implementation yourself: how to write, name, test, branch,
  push or order the work.
- Between implementations, pick the one that gives the person who uses the
  product the best experience: fast, correct, and with nothing to think about.
  Not the one that is easiest to build.

## Waiting

- Never wait with a `sleep` loop, and leave no polling shell in the background.
- Start a build, a test run or a remote run in the background, and do other work
  until it exits. Watch a condition or a log with a monitor tool.
- Give every long or remote run a time limit, so a run that hangs ends and says
  so.
- When the work ends, nothing of it stays behind: no shell, no watcher, no
  worktree, no branch.

## Remote runs

`bin/sah-build-remote` runs a build or test command of the package in the
current folder on the remote build Mac, m3u1. `bin/sah-build` runs it on this
Mac, at once: there is no line and there are no slots, because macOS
shares the processors. Both are in git here. Never run a copy in `/tmp`: a
reboot or a clean of `/tmp` removes it.

```
SAH_BUILD_TIMEOUT=3000 ../workflows/bin/sah-build-remote swift test --build-system native
```

- Give the path of the file in your checkout of this repository. From a
  worktree in another folder, give the absolute path.
- The script copies the source (no `.build`, no `.git`) to
  `~/sah-remote/<id>/<name>` on the remote Mac. `<id>` is `md5` of the local
  folder cut to ten characters; `<name>` is the name of the local folder.
- It runs the command through `~/sah-remote/bin/slot` (or `slot-all`,
  `window-slot`) and `~/sah-remote/bin/run-logged` of the remote Mac, and ends
  with the status of the command.
- A run goes to m3u1. The user keeps m5u1 for benchmarks: name it with
  `SAH_REMOTE_HOST=m5u1.local` only when the user says that it is free.
- The script knows the account of each Mac: `runner` on m3u1, your own on m5u1.
  Name only the Mac.
- m3u1 is also a CI runner, so a CI job can work there at the same time. mini-01
  is for CI only: a run that names it stops with exit 73.
- A run without `SAH_REMOTE_WINDOW` does not start on a Mac while a window run
  works or waits there: macOS checks each new test program and takes the key
  focus from the UI tests. It stops with exit 73: use `bin/sah-build` then. A run
  that already works there when a window run comes goes on.
- The script also copies `check_swift_test_summaries.py`, the check of the test
  results, beside that folder, and gives its path to the command in
  `SAH_SWIFT_TEST_CHECK`. So a test script of a package works there with no
  checkout of this repository:
  [docs/swift-ci.md](docs/swift-ci.md#the-results-come-from-the-event-stream).
- When the SSH connection fails before the command starts, the script tries the
  connection again, four times in all. It never starts the command a second time.
- `SAH_BUILD_TIMEOUT=<seconds>`, for both scripts: a time limit that starts when
  the run gets its slot. Use it for the limit of a run. A `timeout` around the
  script also counts the wait in the line, so it can end a run that has just
  started. The log has a line "this run has its slot", with the time of the
  wait. At the limit it has a line "LIMIT", the run and all its processes end,
  and the status is 124.
- `SAH_REMOTE_WINDOW=1`: a hosted window or UI test. The run waits in the window
  line of the Mac, so that only one run at a time uses the screen.
- `SAH_REMOTE_EXCLUSIVE=1`: the run takes each slot of the Mac, so no other
  run of ours works beside it.
- Exit 73: low disk on the remote Mac (below 10 GiB free, or below 15 GiB for a
  new copy), a long queue there, a window run there, or mini-01 as the named
  Mac. The message gives the cause. Exit 76: another remote run of the same
  folder is at work.
- When the work ends, remove the remote copy by its exact path.

## Tasks and CI

- CI runs only on `main`, in each of our repositories. It is the check at the
  end: it checks when we think that we are all done.
- A push of work in progress has `[skip ci]` in the message of its head commit
  (the last commit of the push). Such a push starts no run.
- A new run replaces the older run of the same repository. Do not start a run
  by hand for a different branch: it cancels the run of `main` and does no work.
- Work on the task cards at all times. Every open card has someone on it.
- CI work (reading a red run, fixing it, watching a run) is one more task in
  parallel. It is never a reason to hold a card.
- The inputs of the shared CI and the test contract are in
  [docs/swift-ci.md](docs/swift-ci.md).

## Documentation is for agents

The user's decision: coding agents use these packages, not people.

- The guide of a package is its root `AGENTS.md`, and `CLAUDE.md` imports it with
  `@AGENTS.md`. It holds a full host that compiles, the API for each task, the usual
  mistakes, the rules of a change and the tests. `AGENTS.md` of EditorKit is the model.
- Longer pages are plain Markdown in `Docs/`, with relative links. `AGENTS.md` names
  each one and tells when to read it.
- No DocC catalog, no documentation plugin, no documentation site and no documentation
  job in CI. Do not add one again.
- A change of an API or a behavior changes its `///` comment, its page and `AGENTS.md`
  in the same commit. To keep a listing correct, compile it in a test target.

## README sections marked KEEP

Any rewrite of a `README.md`, including one by `make-readme`, keeps each section
between `<!-- KEEP: <name> -->` and `<!-- /KEEP -->` word for word, markers
included. The file of the package tells when the section itself may change.

## Screenshot tests

This section holds for each package with a `ScreenshotTests/` package. The
screenshot tests make the review gallery, which is the only check on colour and
look. The file of the package gives the commands to make and open it.

- Each run writes the full gallery again.
- The test runner needs Screen Recording access, and the Mac must have a
  logged-in session that is not locked.
- CI never runs these tests. Run them locally.
- The tests read no pixel and compare no image. A test fails only when a screen
  cannot show or the page does not show an image. A green run does not tell you
  that the screens look correct. A person must look at the page.
- When you add or change a key screen, give it a title and a dated note that
  tells what to look at.
- Galleries of different packages can start at the same time. They wait for the
  UI test gate of the Mac and run one at a time.
- The rules of the gallery are in `style.md` of EditorKit, "Review gallery".
