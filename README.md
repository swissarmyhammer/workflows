# workflows

Reusable GitHub Actions workflows for the swissarmyhammer repositories.

This repository holds the shared CI in one place, so each calling repository
carries one short workflow file. `swift-ci.yaml` builds and tests a Swift
package under the org test contract: unit tests run at the root, integration
tests run as a separate, named target, and the unit job runs first. The shared
Swift CI runs only for `main`, and a new run replaces the older one.

```yaml
# .github/workflows/ci.yml in a calling repository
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
      integration-package-path: IntegrationTests
```

## What is here

| File | Use |
| --- | --- |
| `.github/workflows/swift-ci.yaml` | Build and test a Swift package: a unit job, an opt-in integration job, and one job for each example app. The tests run with Swift Testing's backtrace record for thrown errors off (`swift-error-backtraces: true` turns it on). |
| `.github/workflows/ci.yaml` | Build, test, format and lint a Rust crate with cargo-nextest, rustfmt and clippy. |
| `.github/actions/swift-test` | Run `swift test` with selectors, and read the results from the event stream file of Swift Testing: a failed test, a run that did not end, a test target that did not run and a run that measured nothing fail. Its `check_swift_test_summaries.py` also serves a script of a package. |
| `.github/actions/swift-dependencies` | Keep a local copy of the large git repositories on the runner, so git reads them from the disk for the rest of the job. |
| `.github/actions/swift-sweep` | At the start and at the end of a job, end the SwiftPM processes that stayed in the workspace. |
| `bin/sah-build-remote`, `bin/sah-build`, `bin/sah-build-limit` | Run a build or test command of a package on a remote build Mac, or on this Mac. The third file is the time limit of a run. See "Remote runs" in [AGENTS.md](AGENTS.md). |

## Documentation

The rules that all the Swift packages share, for the agents and the people who
work on them: [AGENTS.md](AGENTS.md).

The org test contract, the two accepted repository shapes, and every input of
`swift-ci.yaml` and `swift-test`: [docs/swift-ci.md](docs/swift-ci.md).
