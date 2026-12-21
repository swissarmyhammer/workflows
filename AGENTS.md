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

## Tasks and CI

- Work on the task cards at all times. Every open card has someone on it.
- CI work (reading a red run, fixing it, watching a run) is one more task in
  parallel. It is never a reason to hold a card.
- The inputs of the shared CI and the test contract are in
  [docs/swift-ci.md](docs/swift-ci.md).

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
