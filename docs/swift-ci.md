# Swift CI

Reference for `.github/workflows/swift-ci.yaml` and the actions it calls:
`.github/actions/swift-test`, `.github/actions/swift-dependencies` and
`.github/actions/swift-sweep`.

## The test contract

Each Swift repository obeys this contract:

- `swift test` at the root of the repository runs all the unit tests, and only
  the unit tests. A green run means that all the tests ran: the reported count
  shows what ran, and the configuration does not skip a test.
- The integration tests run as a separate target, and the command names that
  target. An integration test uses a real model, a network, a GPU, or much
  wall-clock time.
- Do not select the tests with an environment variable. Select the tests with
  test filters or with a test package. The `integration-gate-env` inputs stay
  only for the legacy callers, until those callers migrate.
- CI runs the unit job before the integration job. A fast unit failure must
  stop the run before the integration job takes the runner. `swift-ci.yaml`
  orders these two jobs with `needs:`. A workflow that a repository writes
  itself must set its own `needs:` edge. Without that edge, one integration
  job held the only self-hosted runner for 80 minutes, while the unit job
  stayed in the queue.

## CI runs only on `main`

CI is the check at the end: it checks when we think that we are all done.

- The shared CI runs only for `main`. Each job of `swift-ci.yaml` has the
  condition `github.ref == 'refs/heads/main'`. A run of a branch, a tag or a
  pull request skips all jobs and takes no runner.
- A calling workflow has the triggers `push` to `main` and `workflow_dispatch`.
  It has no `pull_request` trigger.
- A new run replaces the older run of the same repository. The calling workflow
  has one fixed `concurrency` group and `cancel-in-progress: true`. The name of
  the group is `ci-refs/heads/main` in each repository.
- A push of work in progress has `[skip ci]` in the message of its head commit
  (the last commit of the push). Such a push starts no run and cancels no run.
- Start a run by hand only for `main`: `gh workflow run ci.yml --ref main`. A
  run for a different branch cancels the run of `main` and then does no work.

## The two accepted shapes

A repository obeys the contract in one of two shapes.

### Shape 1: selectors in one package

Keep the unit test targets and the integration test targets in the root
package. `test-filter` and `test-skip` control the unit job.
`integration-filter` and `integration-skip` control the integration job.

`--filter` and `--skip` both compare a regular expression with
`<test-target>.<test-case>/<test>`. The name of a test target therefore
selects that target. Put the slow tests in their own test target. Give the
target a name that starts with a prefix. The unit job then skips that prefix,
and the integration job filters on it.

This example runs the fast tests in one job, and the real-model tests in a
second job. The integration test targets of the package share the
`AcmeRealModel` prefix, so each selector names that prefix one time.

```yaml
name: CI

on:
  push:
    branches: [main]
  workflow_dispatch:

concurrency:
  group: ci-refs/heads/main
  cancel-in-progress: true

jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      test-skip: AcmeRealModel
      integration-filter: AcmeRealModel
      integration-no-parallel: true
```

### Shape 2: a nested integration package

Put the integration suite in its own package, for example
`IntegrationTests/Package.swift`, which depends on the root package by a
path. Set `integration-package-path`, and the integration job builds that
package and runs `swift test --package-path` on it. `integration-filter`,
`integration-skip` and `integration-no-parallel` apply to that run.

The integration job runs after the unit job, through `needs:`, and it is the
only job that builds the integration package. The root build does not compile
these tests, so a compile error in them shows in the integration job.

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      integration-package-path: IntegrationTests
      integration-no-parallel: true
```

If the integration suite depends on mlx-swift, set
`integration-metallib-glob`. The workflow then finds the `default.metallib`
in the package's `.build` and copies it next to each `.xctest` bundle, under
both probe names (`default.metallib` and `mlx.metallib`), before the tests
run.

A repository that writes its own CI steps instead of calling `swift-ci.yaml`
must run its integration package after its unit tests too.

### A suite that starts an executable of the root package

The integration job removes the root `.build` at its start, and the nested
package build writes its products under `IntegrationTests/.build`. Thus no
product of the root package stands at `.build/debug` in that job. A test that
starts such a product as a subprocess, and reads it at
`.build/debug/<name>`, does not find it.

Set `integration-root-products` to the names of those products. The job then
runs `swift build --product <name>` at the repository root, for each name,
before the tests run.

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      integration-package-path: IntegrationTests
      integration-root-products: mcp-test-server
```

The unit job needs no such input. Its `swift build --build-tests` at the root
builds every product of the root manifest.

## A suite that needs a large runner

The runners of the pool do not all have the same memory. A real-model suite
can need more than the smallest runner has. Give the large runners a label of
their own, such as `large-memory`, and set `integration-runs-on` to the labels
the integration job asks for. GitHub gives the job only to a runner that has
every label in the list.

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      integration-package-path: IntegrationTests
      integration-runs-on: '["self-hosted","macOS","large-memory"]'
```

The unit job keeps `[self-hosted, macOS]`, so it still runs on any runner.
When every large runner is busy, the integration job waits for one.

### A suite that needs the screen

Several runners can share one Mac. They then share its one screen and its one
key window, and a click or a key of one job can land in the window of another.
One runner of each Mac therefore has the label `screen`. The example jobs ask
for it by default. An integration suite that opens windows asks for it too:

```yaml
      integration-runs-on: '["self-hosted","macOS","screen"]'
```

Examples that only build, and open no window, do not need the screen. They give
other labels, and their legs then skip the check of the UI session:

```yaml
      examples-runs-on: '["self-hosted","macOS"]'
```

The check of the UI session is `.github/actions/ui-session-check/`. It fails
unless the runner user owns the console and the screen of its console session
is not locked. It reads only the entry of `IOConsoleUsers` that belongs to the
runner user and is on the console, not another GUI session of the Mac (fast
user switching, Screen Sharing or Remote Desktop). To run its tests:

```sh
python3 -I tests/ui-session-check/test_check_ui_session.py
```

## Integration tests in shards

Tests that hold a model on the GPU run one at a time in one process, and a long
suite list then takes a long time. `integration-shards` splits the list into
test processes that run at the same time, in the one integration job:

```yaml
    with:
      integration-package-path: IntegrationTests
      integration-no-parallel: true
      integration-shards: |
        LeakIntegrationTests VisionIntegrationTests
        DecideIntegrationTests SamplerIntegrationTests
```

- Each line is one shard, with selectors in the form of `integration-filter`.
  One more shard runs each test that no line selects. The example thus runs
  three processes, and a new suite always runs.
- Write the value with `|`. The form `>` makes one line of it, and so one shard.
- A selector is a regular expression that can match a part of a name. A test
  that two lines select runs two times.
- The job builds the tests one time. Each line of the log starts with
  `[shard <number>]`, and each shard prints its time at its end. Use the times to
  move suites between the lines.
- The job waits for every shard, and fails when one of them fails or when a line
  selects no test.
- The shards share the GPU, the files and the memory of the runner. Set
  `integration-runs-on` when the models of all shards do not fit on each runner.
- `integration-skip`, `integration-no-parallel` and
  `integration-max-parallel-width` apply to each shard. `integration-filter` and
  `integration-gate-env` cannot be combined with shards.

The tests of the shards:

```sh
python3 -I tests/swift-test-summaries/test_shards.py
```

## `swift test` exits 0 when it matches nothing

`swift test` writes `warning: No matching test cases were run` and exits 0 when
the selectors match no test. A job that measured nothing must not report green.
The `swift-test` action reads that warning and fails the step. The two jobs of
`swift-ci.yaml` that run tests with selectors, the unit job and the integration
job, use the action, so a selector that names a target which was renamed away
fails the job. The docs job and the examples jobs run a script of the caller.
The action does not read a `swift test` in such a script.

## `swift test` exits 0 when it loses a summary line

SwiftPM 6.4 reads the output of each test process in chunks of at most 4096
bytes, and decodes each chunk by itself. When a chunk ends inside a multi-byte
UTF-8 character, the decode fails and SwiftPM drops the chunk with no notice.
A full chunk occurs when SwiftPM reads late, as on a runner under load. Swift
Testing starts each line with a multi-byte symbol, so the cut often falls
inside a character. Then the summary line of a run, or a failure, is not in
the log, and `swift test` still exits 0.

The `swift-test` action reads the log after the run, and fails the step when:

- A test run that started has no summary line (Swift Testing:
  `Test run started.` and `Test run with N tests ... passed|failed after`;
  XCTest: `Test Suite 'All tests'` or `'Selected tests'` `started` and
  `passed|failed`).
- A summary line has no run that started.
- With no `filter` and no `skip`: the count of runs of each test library is
  not the count of test targets in the manifest. `swift test` starts one
  XCTest process and one Swift Testing process for each test target. A loss
  that takes the end of one run and the start of the next leaves the other
  runs paired, so only this count shows it. The action reads the count with
  `swift package --ignore-lock dump-package` before the run.

With a `filter` or a `skip`, SwiftPM starts no Swift Testing process when the
selectors match only XCTest tests, so the action checks only the pairs.

The check is `.github/actions/swift-test/check_swift_test_summaries.py`. It
needs only `python3`, which is on each macOS runner. Every repository that
calls `swift-ci.yaml` or the action gets the check, with no script of its
own. To run its tests:

```sh
python3 -I tests/swift-test-summaries/test_swift_test_summaries.py
```

## Thrown errors carry no backtrace

Swift Testing hooks `swift_willThrow` and records a backtrace for every thrown
Swift error, so that a test that fails on a thrown error can show where the
error was thrown from. The record is made for each throw, also for one that
the code catches (`try?`, `do`/`catch`), and each record walks the stack and
takes one lock that all threads of the test process share.

Code that throws often thus runs slowly in a parallel test run. A JSON decoder
that probes each type with `try?` throws several times for each value. In
FoundationModelsACPAgent about 45 of 76 threads of the test process stood
blocked on that lock: the suite of 3,879 tests takes 121 s with the record
off, and did not finish in 1,000 s with it on.

`swift-ci.yaml` therefore sets `SWT_SWIFT_ERROR_BACKTRACING_ENABLED=0` in the
environment of every job, and `TEST_RUNNER_SWT_SWIFT_ERROR_BACKTRACING_ENABLED=0`
for the test runners that `xcodebuild` starts in the examples job. Swift
Testing reads the variable one time, before the first test, so a test cannot
set it for itself: only the process that starts the tests can.

What is lost: a test that fails on a thrown error reports the error and the
test, but not where the error was thrown from. A failed `#expect` or
`#require` reports its source location as before. To get the backtraces for
one caller, while that caller hunts such a failure:

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      swift-error-backtraces: true
```

The `swift-test` action sets nothing itself. A repository that calls the
action from its own steps sets the variable in the `env:` of that step or of
its job. The same holds for a local run:

```sh
SWT_SWIFT_ERROR_BACKTRACING_ENABLED=0 swift test
```

## Dependencies: fast, and within a time limit

SwiftPM gets each dependency with git. In each new checkout of a dependency it
also clones the submodules of that dependency from the network, so each build
tree of each package (`.build` and `IntegrationTests/.build`) clones them
again. Two things can then hold a runner:

- A transfer that stops. The workflow sets `GIT_HTTP_LOW_SPEED_LIMIT=1000` and
  `GIT_HTTP_LOW_SPEED_TIME=60`, so git ends a transfer that gets fewer than
  1000 bytes each second for 60 seconds. This also ends a clone that
  `git submodule update` starts.
- A transfer that is slow. A runner received llama.cpp (540 MB, the submodule
  of llama-cpp-swift) at 230 KB each second, which is 40 minutes for each new
  tree. That is above the low-speed limit, so git does not end it.

The unit job, the integration job and the docs job of `swift-ci.yaml` therefore
do two things before they build:

1. One step, the `swift-dependencies` action, keeps one bare copy of each
   repository in `dependency-mirrors` on the runner, in
   `~/Library/Caches/swissarmyhammer-ci/git-mirrors/<host>/<path>.git`, and
   tells git to read that copy in place of the URL for the rest of the job
   (`url.<copy>.insteadOf` and `protocol.file.allow=always`, through the
   `GIT_CONFIG_*` variables in `$GITHUB_ENV`). A clone from a local path links
   the object files, so the submodule clone takes seconds and a new tree adds
   no disk use. The first job on a runner makes the copy with
   `git clone --bare`, beside its place, and renames it into place. Each
   later job runs `git fetch` for the branches and the tags. `/usr/bin/lockf`
   holds a lock on the copy for that time, so two jobs on one machine are
   safe: a job waits for a job that makes the copy, and does not wait for a
   job that fetches into it. The step has `timeout-minutes: 60` and
   `continue-on-error: true`. With no copy, git reads the network.
2. One step for each package runs `swift package resolve`, in up to two
   attempts. The first has six tenths of `resolve-timeout-minutes`: a fetch
   that GitHub stopped answering ends there, with its child processes. The
   second attempt makes every checkout again, because an attempt that was
   ended or that failed leaves a checkout that SwiftPM takes for whole and
   the build cannot use. After a stall the bare clones in `.build` are kept;
   after a failure they are made again too. A step that fails both attempts
   removes the checkouts, so the next run does not build on them.

The build step that follows fetches nothing, and has a limit of
`build-timeout-minutes`.

To add a repository to `dependency-mirrors`, measure first: a copy pays when
the repository is large and is a submodule of a dependency. The submodules of
the callers today are llama.cpp (535 MB), mlx (73 MB), SQLiteLib (28 MB),
tree-sitter-swift (18 MB) and mlx-c (6 MB). Only llama.cpp is in the default.

## A SwiftPM process that stays in the workspace

A `swift test` that hangs, in a run that is then cancelled, can stay alive on
a runner: its shell ends, and `swift-test` with its `swiftpm-testing-helper`
goes to pid 1. One such pair lived three days with 98 GB and the SwiftPM lock
of the `.build` folder of its package. Each later job of that package on that
runner then failed with `Another instance of SwiftPM is already running`.

Each job of `swift-ci.yaml` thus runs the `swift-sweep` action two times: as
its first step, for what an earlier job left, and as its last step, with
`if: always()`, for what the job itself leaves after a time limit or a
cancellation. The action is one shell step:

- `pgrep` gives the processes of the runner user with the executable name
  `swift-build`, `swift-test`, `swift-package` or `swiftpm-testing-helper`.
- `lsof -a -d cwd -p <pid>` gives the working directory of each one. Only a
  process whose working directory is inside `$GITHUB_WORKSPACE` goes on.
- The step prints each such process as a warning (process id, age, command
  line) and ends it by process id: SIGTERM, then SIGKILL after 5 seconds.

Two runner services on one Mac have two work folders, so a job of another
package at the same moment is never touched. The step never fails.

The time limits are the `timeout-minutes` of the steps and of the jobs.

## Keep the forensic files of the integration job

Set `integration-artifacts-path` to the directory that the integration suite
writes its transcripts, logs or recordings to. The integration job then uploads
that path as an artifact with the name `integration-artifacts`.

The upload runs after the tests in all conditions: after a clean run, after a
failure, after a time limit, and after a cancellation. Thus a run that hangs
for 30 minutes with no output still keeps the files that show what happened.
A run that writes no file uploads nothing, and the job stays green.

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      integration-package-path: IntegrationTests
      integration-artifacts-path: IntegrationTests/.build/recordings
```

## An upload never decides the result of a job

The workflow uploads four artifacts: `test-hang-samples`,
`integration-hang-samples`, `integration-artifacts`, and
`examples-<example>-results` (the `.xcresult` bundles of a failed examples
leg). The Actions artifact storage of an account has a quota for the billing
period. When it is used up, GitHub refuses each new upload, and deleting
artifacts does not free it before the period ends.

So each upload step has `continue-on-error: true`. An upload that GitHub
refuses shows as a warning on the step, the files of that run are lost, and
the job keeps the result that its tests gave it.

A failed examples leg stays readable without its artifact. Before the upload,
one step prints the test summary of each bundle in
`.build/examples/<example>/` into the job log, with
`xcrun xcresulttool get test-results summary --path <bundle>` (Xcode 16 and
later). The summary is JSON: the counts of the tests, and each failed test
with its failure text. The step never fails: a folder with no bundle prints
nothing, and a bundle that the tool cannot read prints the error of the tool.

## Secrets for the examples job

A reusable workflow gets no secret of its caller unless it declares the
secret. `swift-ci.yaml` declares four, each optional, for a caller whose
example scripts sign the apps they build:

| Secret | Use |
| --- | --- |
| `APP_STORE_CONNECT_KEY` | The private key (the text of the `.p8` file) of an App Store Connect API key. |
| `APP_STORE_CONNECT_KEY_ID` | The key ID of that API key. |
| `APP_STORE_CONNECT_ISSUER_ID` | The issuer ID of that API key. |
| `CI_KEYCHAIN_PASSWORD` | The password of the keychain that the script uses for code signing. |

The workflow gives each one, as an environment variable of the same name, to
the two steps of the examples job that run a script of the caller:
`./Scripts/test-examples.sh <name>` and
`./Examples/Scripts/build-example-ios.sh <name>`. It does nothing else with
them: the signing is in the script of the caller. No other job and no other
step gets them.

A caller passes all of its secrets, or names them:

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    secrets: inherit
    with:
      examples: '["TextPad"]'
```

```yaml
    secrets:
      APP_STORE_CONNECT_KEY: ${{ secrets.APP_STORE_CONNECT_KEY }}
      APP_STORE_CONNECT_KEY_ID: ${{ secrets.APP_STORE_CONNECT_KEY_ID }}
      APP_STORE_CONNECT_ISSUER_ID: ${{ secrets.APP_STORE_CONNECT_ISSUER_ID }}
      CI_KEYCHAIN_PASSWORD: ${{ secrets.CI_KEYCHAIN_PASSWORD }}
```

A caller that passes none is not affected: the four variables are empty.

## The nightly documentation check

A script that builds the DocC archive of each module takes 10 to 20 minutes, so
it does not run on each push. But a check that nobody runs lets broken links
come to `main`. So a package runs it one time each night, with its own workflow
file beside `ci.yml`:

```yaml
# .github/workflows/docs.yml in a calling repository
name: Documentation

on:
  schedule:
    - cron: "17 8 * * *"
  workflow_dispatch:

concurrency:
  group: docs
  cancel-in-progress: true

jobs:
  docs:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      docs-script: Scripts/check-docs.sh
      docs-timeout-minutes: 45
```

- `docs-script` runs the docs job, and only that job. The unit job, the
  integration job and the examples job do not run.
- The time of `cron` is UTC. Give each package a different minute, and not
  minute 0, when GitHub starts many scheduled runs late. A scheduled run
  always checks the default branch. The job runs only for `main`.
- The group of `concurrency` is not the group of `ci.yml`. Thus a push does not
  cancel the nightly run, and the nightly run does not cancel a push run.
- A new documentation run replaces the older one. The check publishes nothing, so
  a cancelled run leaves nothing half done.
- The job opens no window, so it does not ask for the label `screen`.
- Start it by hand with `gh workflow run docs.yml`.

A red nightly run does not make a run of `ci.yml` red. GitHub sends a
notification to the person who last changed the `cron` line.

## Inputs of `swift-ci.yaml`

All inputs are optional. A caller that gives no input builds the package and
runs `swift test` with no selectors.

| Input | Type | Default | Use |
| --- | --- | --- | --- |
| `developer-dir` | string | `""` | Path to an `Xcode.app/Contents/Developer` to export as `DEVELOPER_DIR`. |
| `test-filter` | string | `""` | `--filter` selectors for the unit test job. Separate them with spaces or newlines. |
| `test-skip` | string | `""` | `--skip` selectors for the unit test job. |
| `test-no-parallel` | boolean | `false` | Give `--no-parallel` to the unit test job. |
| `test-max-parallel-width` | string | `""` | The largest number of test cases that Swift Testing runs at one time in the unit test job, a whole number above 0. Experimental: see [A bound on the tests that run at one time](#a-bound-on-the-tests-that-run-at-one-time). |
| `swift-error-backtraces` | boolean | `false` | Set to `true` to let Swift Testing record a backtrace for each thrown Swift error, so a test that fails on a thrown error shows where the error was thrown from. Off by default: see [Thrown errors carry no backtrace](#thrown-errors-carry-no-backtrace). |
| `test-timeout-minutes` | number | `360` | Time limit of the `swift test` step of the unit job, in minutes. |
| `test-sample-after-minutes` | number | `0` | When above 0, a unit `swift test` still running after this many minutes is taken as hung: the step samples and kills the test processes in the workspace of the job, and the job uploads the samples as `test-hang-samples`. |
| `integration-filter` | string | `""` | `--filter` selectors for the integration job. Setting this runs the job. |
| `integration-skip` | string | `""` | `--skip` selectors for the integration job. Setting this runs the job. |
| `integration-no-parallel` | boolean | `false` | Give `--no-parallel` to the integration job. |
| `integration-shards` | string | `""` | One shard for each line of selectors, and one for the other tests. The shards run at the same time. See "Integration tests in shards". |
| `integration-max-parallel-width` | string | `""` | The same bound as `test-max-parallel-width`, for the integration job. |
| `integration-package-path` | string | `""` | Path to a nested integration package. Setting this runs the integration job. |
| `integration-metallib-glob` | string | `""` | `find(1)` glob that finds a `default.metallib` to copy next to the `.xctest` bundles. |
| `integration-root-products` | string | `""` | Names of products of the ROOT package that the integration job builds at the repository root, before the tests run. Set this for a suite that starts one of them as a subprocess. |
| `integration-runs-on` | string | `'["self-hosted","macOS"]'` | JSON array of the runner labels the integration job asks for. Set it to send the job only to runners with a label of their own, such as `large-memory`. |
| `job-timeout-minutes` | number | `180` | Time limit of the Build & test job, of the integration job and of the docs job, in minutes. A job that stops then frees the shared runner. |
| `resolve-timeout-minutes` | number | `10` | Time limit of the step that runs `swift package resolve` for a package, in minutes. The step makes up to two attempts. The first has six tenths of this limit, so a fetch that stalls ends and leaves time for the second; the limit is for both together. |
| `build-timeout-minutes` | number | `40` | Time limit of each build step, in minutes. The slowest green build of the callers took 21 minutes. |
| `dependency-mirrors` | string | `https://github.com/ggml-org/llama.cpp.git` | URLs of the large git repositories that each runner keeps one local copy of. Set to `''` to keep no copy. |
| `integration-artifacts-path` | string | `""` | Path that the integration job uploads as an artifact after the tests. Setting this keeps the forensic files of a failed run. |
| `example-targets` | string | `""` | Names of more executable targets to build one by one. |
| `docc-target` | string | `""` | Name of a library target to build a DocC catalog for. |
| `docc-coverage-script` | string | `""` | Script that fails on a DocC coverage gap. |
| `docs-script` | string | `""` | Path to the script that checks the documentation of the whole package. Setting this runs the docs job, and only that job: see [The nightly documentation check](#the-nightly-documentation-check). |
| `docs-timeout-minutes` | number | `45` | Time limit of the step that runs `docs-script`, in minutes. |
| `integration-gate-env` | string | `""` | LEGACY. Name of an environment variable that unlocks a gated suite. |
| `integration-xctest-glob` | string | `""` | LEGACY. `find(1)` glob that finds the `.xctest` bundle. |

Set `test-no-parallel` or `integration-no-parallel` for a test target that lets
only one test hold a resource at a time. Swift Testing starts the time limit of
a test before the test takes such a turnstile. Thus a parallel run spends the
limit on queue time, and a queued suite fails in the same way as a hang.

### A bound on the tests that run at one time

Set `test-max-parallel-width` or `integration-max-parallel-width` for a large
suite whose tests pass their time limits on an idle runner and fail them on a
busy one. With no bound, Swift Testing starts all test cases at once, and the
time limit of each test case starts with it, so the limit also counts the time
that the test waits for a thread. With a bound, a test case waits for its turn
before its time limit starts.

The step gives the value to the test process as
`SWT_EXPERIMENTAL_MAXIMUM_PARALLELIZATION_WIDTH`. Swift Testing marks this
variable as experimental, so a later Swift can drop it. Then the suite runs as
with no input. A value that is not a whole number above 0 fails the step. With
`test-no-parallel` or `integration-no-parallel` set, Swift Testing runs one
test case at a time and does not use the bound.

FoundationModelsMultitool has about 6,200 tests and sets 64, two times the 32
cores of its runner. In one measurement, the longest test body of its two
slowest suites went from about 15 s to less than 1.5 s, and the whole run took
about as long as before.

## The legacy integration inputs

`integration-gate-env` and `integration-xctest-glob` stay available for the
repositories that already use them. They have two limitations.

- They select the tests with an environment variable, not with a target.
- Exactly ONE `.xctest` bundle runs. The workflow reads the glob with
  `head -n 1`. If the glob finds more than one bundle, only the first bundle
  runs. The other bundles do not run, and they do not report.

Do not use these inputs for new work. Use `integration-filter`,
`integration-skip` or `integration-package-path`, because `swift test` runs
each bundle that the selectors match. The workflow stops with an error if a
caller gives `integration-gate-env` together with `integration-filter`,
`integration-skip` or `integration-package-path`.

`integration-metallib-glob` is not legacy. It works with
`integration-package-path`, where the glob searches the nested package's
`.build`, and it also works on the legacy `integration-gate-env` path, where
the glob searches the root `.build`.

## The `swift-test` action

Use this action directly if your repository writes its own CI steps instead of
calling `swift-ci.yaml`.

```yaml
      - uses: swissarmyhammer/workflows/.github/actions/swift-test@main
        with:
          filter: AcmeRealModel
          skip: AcmeFullDataset
          no-parallel: true
```

| Input | Default | Use |
| --- | --- | --- |
| `filter` | `""` | `--filter` selectors, separated by spaces or newlines. |
| `skip` | `""` | `--skip` selectors, separated by spaces or newlines. |
| `no-parallel` | `"false"` | Set to `true` to give `--no-parallel`. |
| `shards` | `""` | One `swift test` process for each line of selectors, and one for the other tests, all at the same time. Cannot be combined with `filter`. |
| `max-parallel-width` | `""` | The largest number of test cases that Swift Testing runs at one time, a whole number above 0. The step exports it as `SWT_EXPERIMENTAL_MAXIMUM_PARALLELIZATION_WIDTH`. Leave empty to set nothing. |
| `package-path` | `""` | Path given as `--package-path`. Leave empty to test the package in the working directory. |
| `sample-after-minutes` | `"0"` | When above 0, a run still going after this many minutes is taken as hung: the step samples each test process whose working directory is inside `$GITHUB_WORKSPACE` into `$RUNNER_TEMP/test-hang-samples`, prints the call graphs, and kills those processes. |

The action fails the step when `swift test` fails, when the selectors match no
test, and when the log lost the summary line of a test run (see above). For a
time limit, put `timeout-minutes` on the step that uses the action.

## The `swift-sweep` action

Use this action directly if your repository writes its own CI steps instead
of calling `swift-ci.yaml`: as the first step of the job, and as its last
step with `if: always()`. It has no input, and never fails the step. See
[A SwiftPM process that stays in the workspace](#a-swiftpm-process-that-stays-in-the-workspace).

```yaml
      - uses: swissarmyhammer/workflows/.github/actions/swift-sweep@main
      - uses: actions/checkout@v7
      - timeout-minutes: 40
        run: swift build --build-tests
      - if: always()
        uses: swissarmyhammer/workflows/.github/actions/swift-sweep@main
```

## The `swift-dependencies` action

Use this action directly, one time in a job and before the first
`swift package resolve`, if your repository writes its own CI steps instead of
calling `swift-ci.yaml`.

```yaml
      - timeout-minutes: 60
        continue-on-error: true
        uses: swissarmyhammer/workflows/.github/actions/swift-dependencies@main
        with:
          mirrors: https://github.com/ggml-org/llama.cpp.git
      - timeout-minutes: 10
        run: swift package resolve || swift package resolve
```

| Input | Default | Use |
| --- | --- | --- |
| `mirrors` | `""` | URLs of the git repositories to keep a local copy of, separated by spaces or newlines. |

The action never fails by itself. A local copy that cannot be made or
refreshed is a warning, and git then reads the network. The first job on a
runner clones each repository from the network, so give the step a long
`timeout-minutes`, and `continue-on-error: true` for the case that it reaches
that limit.
