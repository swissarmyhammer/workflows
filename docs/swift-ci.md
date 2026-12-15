# Swift CI

Reference for `.github/workflows/swift-ci.yaml`, `.github/actions/swift-test`
and `.github/actions/swift-dependencies`.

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
  orders its two jobs with `needs:`. A workflow that a repository writes
  itself must set its own `needs:` edge. Without that edge, one integration
  job held the only self-hosted runner for 80 minutes, while the unit job
  stayed in the queue.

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
  pull_request:
  workflow_dispatch:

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

The workflow enforces the two requirements of this shape:

- The unit job builds the integration package on EVERY run. The root build
  does not compile these tests. Without this build step, the tests can break
  between runs, and no run shows the breakage.
- The integration job runs after the unit job, through `needs:`.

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
must obey the same two requirements itself.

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

The unit and example jobs keep `[self-hosted, macOS]`, so they still run on
any runner. When every large runner is busy, the integration job waits for
one.

## `swift test` exits 0 when it matches nothing

`swift test` writes `warning: No matching test cases were run` and exits 0 when
the selectors match no test. A job that measured nothing must not report green.
The `swift-test` action reads that warning and fails the step. Both jobs of
`swift-ci.yaml` use the action, so a selector that names a target which was
renamed away fails the job.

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

Before each build, both jobs of `swift-ci.yaml` call the `swift-dependencies`
action, which does two things:

1. It keeps one bare copy of each repository in `dependency-mirrors` on the
   runner, in `~/Library/Caches/swissarmyhammer-ci/git-mirrors`, and tells git
   to read that copy in place of the URL for the rest of the job
   (`url.<copy>.insteadOf` through the `GIT_CONFIG_*` variables). A clone from
   a local path links the object files, so the submodule clone takes seconds
   and a new tree adds no disk use. The first job on a runner makes the copy:
   from a clone that a build tree of the runner already has, or else from the
   network. Each later job fetches only what is new, with a limit of 5
   minutes. A fetch that fails keeps the copy and the job continues. A lock
   lets one job at a time change a copy, so two jobs on one machine are safe.
2. It runs `swift package resolve` with a limit of `resolve-timeout-minutes`,
   and one more time when the first attempt fails or reaches the limit. The
   log shows the time of each attempt.

The build step that follows fetches nothing, and has a limit of
`build-timeout-minutes`. At that limit the step ends every process of the
build: see [No process stays after a step](#no-process-stays-after-a-step).

To add a repository to `dependency-mirrors`, measure first: a copy pays when
the repository is large and is a submodule of a dependency. The submodules of
the callers today are llama.cpp (535 MB), mlx (73 MB), SQLiteLib (28 MB),
tree-sitter-swift (18 MB) and mlx-c (6 MB). Only llama.cpp is in the default.

To run the tests of the action:

```sh
python3 -I tests/swift-dependencies/test_swift_dependencies.py
```

## No process stays after a step

A `swift test` that hangs, in a run that is then cancelled, stayed alive on a
runner. GitHub's runner signals only the process of the step. The shell of the
step ended, and `swift-test` with its `swiftpm-testing-helper` went to pid 1,
where the runner's "Cleaning up orphan processes" does not look. One such pair
lived three days with 98 GB and the SwiftPM lock of the `.build`
folder of its package. Each later job of that package on that runner then
failed in "Get the dependencies" with `Another instance of SwiftPM is already
running`.

**On cancel, and at a limit.** Each step of `swift-ci.yaml` that starts
`swift build`, `swift test`, `swift package`, `xcrun xctest` or a script of
the caller runs its command through `swift_process.py` (the `swift-process`,
`swift-test` and `swift-dependencies` actions). The script is the process of
the step, and starts the command in a session of its own, which is also its
own process group. It ends every process of the command with SIGTERM and,
5 seconds later, SIGKILL when:

- the command reaches its time limit. The step fails with status 124, and the
  log says which command reached the limit;
- the run is cancelled, or the step or the job reaches a `timeout-minutes` of
  GitHub. The runner sends SIGINT, 7.5 seconds later SIGTERM, and 2.5 seconds
  later SIGKILL. The script starts on the first signal, and the second signal
  waits until the processes have ended;
- the process that started the script is gone, with no signal at all;
- the command ends by itself and a process of it is still running.

A process that makes a session of its own leaves the process group. Thus the
script also reads the process table each 5 seconds, records each descendant
of the command, and ends each recorded process that is still alive. It ends
by process group id and by recorded process id, never by name. The same
record gives the test processes that `test-sample-after-minutes` samples: the
processes of this run only, not those of another job on the same machine.

**At the start of a job.** The system can end the script itself with SIGKILL,
and the script then ends nothing. So the first step of each job, the
`swift-sweep` action, looks for what an earlier job left:

- a process with the executable name `swift-build`, `swift-test`,
  `swift-package` or `swiftpm-testing-helper`,
- whose working directory or arguments are inside `$GITHUB_WORKSPACE`,
- and which is not below the runner process of this job.

It prints each one as a warning (process id, age, command line), looks again
that the process id still names the same process, and ends it by process id:
SIGTERM, then SIGKILL after 5 seconds. Two runner services on one Mac have
two work folders, so a job of another package at the same moment is never
touched. The step never fails.

To run the tests of both:

```sh
python3 -I tests/swift-process/test_swift_process.py
```

## Keep the forensic files of the integration job

Set `integration-artifacts-path` to the directory that the integration suite
writes its transcripts, logs or recordings to. The integration job then uploads
that path as an artifact with the name `integration-artifacts`.

The upload runs after the tests in all conditions: after a clean run, after a
failure, after a time limit, and after a cancellation. Thus a run that hangs
for 30 minutes with no output still keeps the files that show what happened.
A run that writes no file uploads nothing, and the job stays green.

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
the `xcresult-summary` action prints into the job log, for each bundle in
`.build/examples/<example>/`, the errors of the build, the counts of the
tests, and each failed test with the first 12 lines of its failure text:

```
== BoardApp-build.xcresult
  no build error and no failed test in this bundle
== BoardApp-test.xcresult
  15 tests: 14 passed, 1 failed, 0 skipped, 0 expected failures
  FAILED BoardAppUITests: BoardUITests/testDragMovesTheCard()
      XCTAssertTrue failed
```

The action reads the bundles with `xcrun xcresulttool get build-results` and
`xcrun xcresulttool get test-results summary` (Xcode 16 and later). It never
fails the step: a folder with no bundle, a bundle that cannot be read, and an
Xcode without those subcommands each print a note. Any workflow can use it:

```yaml
      - name: Print the failures in the result bundles
        if: failure()
        uses: swissarmyhammer/workflows/.github/actions/xcresult-summary@main
        with:
          path: .build/results
```

To run the tests of the action:

```sh
python3 -I tests/xcresult-summary/test_xcresult_summary.py
```

```yaml
jobs:
  ci:
    uses: swissarmyhammer/workflows/.github/workflows/swift-ci.yaml@main
    with:
      integration-package-path: IntegrationTests
      integration-artifacts-path: IntegrationTests/.build/recordings
```

## Inputs of `swift-ci.yaml`

All inputs are optional. A caller that gives no input builds the package and
runs `swift test` with no selectors.

| Input | Type | Default | Use |
| --- | --- | --- | --- |
| `developer-dir` | string | `""` | Path to an `Xcode.app/Contents/Developer` to export as `DEVELOPER_DIR`. |
| `test-filter` | string | `""` | `--filter` selectors for the unit test job. Separate them with spaces or newlines. |
| `test-skip` | string | `""` | `--skip` selectors for the unit test job. |
| `test-no-parallel` | boolean | `false` | Give `--no-parallel` to the unit test job. |
| `swift-error-backtraces` | boolean | `false` | Set to `true` to let Swift Testing record a backtrace for each thrown Swift error, so a test that fails on a thrown error shows where the error was thrown from. Off by default: see [Thrown errors carry no backtrace](#thrown-errors-carry-no-backtrace). |
| `test-timeout-minutes` | number | `360` | Time limit of `swift test` in the unit job, in minutes. At the limit the step ends every process of the run and fails. |
| `test-sample-after-minutes` | number | `0` | When above 0, a unit `swift test` still running after this many minutes is taken as hung: the step samples and kills the test processes, and the job uploads the samples as `test-hang-samples`. |
| `integration-filter` | string | `""` | `--filter` selectors for the integration job. Setting this runs the job. |
| `integration-skip` | string | `""` | `--skip` selectors for the integration job. Setting this runs the job. |
| `integration-no-parallel` | boolean | `false` | Give `--no-parallel` to the integration job. |
| `integration-package-path` | string | `""` | Path to a nested integration package. Setting this runs the integration job. |
| `integration-metallib-glob` | string | `""` | `find(1)` glob that finds a `default.metallib` to copy next to the `.xctest` bundles. |
| `integration-root-products` | string | `""` | Names of products of the ROOT package that the integration job builds at the repository root, before the tests run. Set this for a suite that starts one of them as a subprocess. |
| `integration-runs-on` | string | `'["self-hosted","macOS"]'` | JSON array of the runner labels the integration job asks for. Set it to send the job only to runners with a label of their own, such as `large-memory`. |
| `job-timeout-minutes` | number | `180` | Time limit of the Build & test job and of the integration job, in minutes. A job that stops then frees the shared runner. |
| `resolve-timeout-minutes` | number | `10` | Time limit of one attempt of `swift package resolve`, in minutes. Each package gets two attempts before its build. |
| `build-timeout-minutes` | number | `40` | Time limit of each build step, in minutes. The slowest green build of the callers took 21 minutes. |
| `dependency-mirrors` | string | `https://github.com/ggml-org/llama.cpp.git` | URLs of the large git repositories that each runner keeps one local copy of. Set to `''` to keep no copy. |
| `integration-artifacts-path` | string | `""` | Path that the integration job uploads as an artifact after the tests. Setting this keeps the forensic files of a failed run. |
| `example-targets` | string | `""` | Names of more executable targets to build one by one. |
| `docc-target` | string | `""` | Name of a library target to build a DocC catalog for. |
| `docc-coverage-script` | string | `""` | Script that fails on a DocC coverage gap. |
| `integration-gate-env` | string | `""` | LEGACY. Name of an environment variable that unlocks a gated suite. |
| `integration-xctest-glob` | string | `""` | LEGACY. `find(1)` glob that finds the `.xctest` bundle. |

Set `test-no-parallel` or `integration-no-parallel` for a test target that lets
only one test hold a resource at a time. Swift Testing starts the time limit of
a test before the test takes such a turnstile. Thus a parallel run spends the
limit on queue time, and a queued suite fails in the same way as a hang.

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
| `package-path` | `""` | Path given as `--package-path`. Leave empty to test the package in the working directory. |
| `sample-after-minutes` | `"0"` | When above 0, a run still going after this many minutes is taken as hung: the step samples each test process of the run into `$RUNNER_TEMP/test-hang-samples`, prints the call graphs, and ends the processes of the run. |
| `timeout-minutes` | `"0"` | Time limit of `swift test`, in minutes. At the limit the step ends every process of the run and fails. 0 is no limit. Give the limit here and not as `timeout-minutes` of the step. |

The action fails the step when `swift test` fails, when the selectors match no
test, and when the log lost the summary line of a test run (see above). No
process of the run stays after the step: see
[No process stays after a step](#no-process-stays-after-a-step).

## The `swift-process` and `swift-sweep` actions

Use these actions directly if your repository writes its own CI steps instead
of calling `swift-ci.yaml`: `swift-sweep` as the first step of the job, and
`swift-process` in place of each `run` step that starts `swift build`.

```yaml
      - uses: swissarmyhammer/workflows/.github/actions/swift-sweep@main
      - uses: actions/checkout@v7
      - uses: swissarmyhammer/workflows/.github/actions/swift-process@main
        with:
          timeout-minutes: 40
          run: swift build --build-tests
```

| Input of `swift-process` | Default | Use |
| --- | --- | --- |
| `run` | required | The script to run, as in the `run` of a step. bash runs it with `-e` and `-o pipefail`. |
| `timeout-minutes` | `"0"` | Time limit of the script, in minutes. At the limit the step ends every process of the script and fails. 0 is no limit. |

`swift-sweep` has no input, and never fails the step.

## The `swift-dependencies` action

Use this action directly, before the build, if your repository writes its own
CI steps instead of calling `swift-ci.yaml`.

```yaml
      - uses: swissarmyhammer/workflows/.github/actions/swift-dependencies@main
        with:
          package-path: IntegrationTests
          mirrors: https://github.com/ggml-org/llama.cpp.git
```

| Input | Default | Use |
| --- | --- | --- |
| `package-path` | `""` | Path given to `swift package resolve` as `--package-path`. Leave empty to resolve the package in the working directory. |
| `attempt-timeout-minutes` | `"10"` | Time limit of each of the two attempts of `swift package resolve`, in minutes. |
| `mirrors` | `""` | URLs of the git repositories to keep a local copy of, separated by spaces or newlines. |

The action fails the step only when `swift package resolve` fails two times. A
local copy that cannot be made or refreshed is a warning, and git then reads
the network.
