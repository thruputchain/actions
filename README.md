# Thruput GitHub Actions

A collection of reusable GitHub Actions for the thruputchain organization.

## Versioning

There are no release tags. Pin every `uses:` line to a full commit SHA from `main`, which is
what the `workflow-lint` workflow's zizmor policy requires of callers anyway:

```yaml
- uses: thruputchain/actions/cargo-publish@0123456789abcdef0123456789abcdef01234567 # main 2026-10-22
```

`<commit-sha>` in the examples below stands for such a pin. Dependabot keeps the pins in this
repository's own workflows current (`.github/dependabot.yml`).

The tools the reusable workflows install (cargo-deny, cargo-cooldown-check, actionlint, zizmor) are
pinned by version, and by checksum where downloaded, in each workflow's top-level `env:`
(`TOOL_*`). They are constants rather than inputs: a caller gets the versions of the commit it pins
and moves to new ones by moving its pin. Dependabot can't bump them; they need a manual bump.

The reusable workflows' checks are scripts, `checks/<name>/check.sh`: `dependency-policy` for
`rust-dependency-policy`, and `lint` and `zizmor` for `workflow-lint`. Each workflow calls its
checks through the composite action beside the script, as `uses: $/checks/<name>` (GitHub's
self-repository syntax: this repository at the commit running). The scripts also run outside CI: a
dev tool runs them locally, at the commit a repository pins, with the inputs it passes. So they are
an interface. Each caller input reaches its script as the upper-cased variable of the same name
(`manifest-paths` → `MANIFEST_PATHS`), each script lists its variables in its header, and an unset
one takes the workflow's default; `test/test_check_interface.py` holds the workflows to this. The
scripts must run under macOS's bash 3.2 and BSD tools, and their tests run there in CI. Install
steps stay in the workflows, run only on Linux runners and are exempt.

actionlint 1.7.12 rejects `$/` ([rhysd/actionlint#732](https://github.com/rhysd/actionlint/issues/732)),
so `.github/actionlint.yaml` ignores exactly those errors. Callers are unaffected: they name this
repository in full.

## Available Actions

### cargo-publish

Publishes Rust crates to a private cargo registry with strict version validation, from a git tag that
matches the workspace version. Handles stable and pre-release tags alike (`v1.2.3`, `v1.2.3-rc.1`).

**Usage:**
```yaml
- uses: thruputchain/actions/cargo-publish@<commit-sha>
  with:
    git-tag: ${{ github.ref_name }}
    registry-name: ${{ vars.CARGO_REGISTRY_NAME }}
    registry-token: ${{ secrets.CARGO_REGISTRY_TOKEN }}
```

See [cargo-publish/README.md](./cargo-publish/README.md) for detailed documentation.

### cargo-publish-dry-run

Validates Rust crates before publishing by vendoring dependencies, then packaging and build-verifying
every feature combination offline. It does not run tests.

**Usage:**
```yaml
- uses: thruputchain/actions/cargo-publish-dry-run@<commit-sha>
  with:
    cargo-toml-path: './Cargo.toml'
```

See [cargo-publish-dry-run/README.md](./cargo-publish-dry-run/README.md) for detailed documentation.

### cargo-semver-checks

Runs `cargo-semver-checks` against a baseline (by default the nearest release tag reachable from `HEAD`) to catch API-breaking changes that the version bump does not account for.

**Usage:**
```yaml
- uses: thruputchain/actions/cargo-semver-checks@<commit-sha>
  with:
    semver-checks-version: '0.50.0'
    registry-token: ${{ secrets.CARGO_REGISTRY_TOKEN }}
```

Requires `actions/checkout` with `fetch-depth: 0`, since the git baseline comes from local history. Pass `registry-token` only in jobs that build code you trust with it — Cargo build scripts inherit the credential.

**Outputs:** `baseline` (the baseline compared against), `skipped` (`true` when no baseline was found).

See [cargo-semver-checks/README.md](./cargo-semver-checks/README.md) for detailed documentation.

### cargo-version-tag

Parses Cargo workspace version, validates all crates have matching versions, and creates a local
git tag (it does not push it).

**Usage:**
```yaml
- uses: thruputchain/actions/cargo-version-tag@<commit-sha>
  with:
    cargo-toml-path: './Cargo.toml'
```

See [cargo-version-tag/README.md](./cargo-version-tag/README.md) for detailed documentation.

### cargo-release-tag

Tags HEAD with the crate version, pushes the tag, and decides whether this commit is the release
commit for that version, consulting the registry when the remote tag already sits on another
commit. Gate the publish steps on its `released` output.

**Usage:**
```yaml
- id: tag
  uses: thruputchain/actions/cargo-release-tag@<commit-sha>
  with:
    packages: crate-a crate-b
    github-token: ${{ github.token }}
```

See [cargo-release-tag/README.md](./cargo-release-tag/README.md) for detailed documentation.

### cargo-yank

Yanks (or un-yanks) one version of the workspace crates from crates.io or a private registry.
A version the registry has never seen is skipped per crate, but the run fails if nothing was
yanked at all.

**Usage:**
```yaml
- uses: thruputchain/actions/cargo-yank@<commit-sha>
  with:
    version: '1.2.3'
    registry-name: ${{ vars.CARGO_REGISTRY_NAME }}
    registry-token: ${{ secrets.CARGO_REGISTRY_TOKEN }}
```

See [cargo-yank/README.md](./cargo-yank/README.md) for detailed documentation.

### crates-io-publish

Publishes a group of same-version crates to crates.io, and is safe to re-run. Crates that don't exist
yet are created with a bootstrap token, which also registers the calling workflow as their trusted
publisher. New versions of existing crates publish through trusted publishing (GitHub OIDC), with no
stored token. Versions already published are skipped, once shown to come from the release tag.

It runs in two modes around `cargo-release-tag`: `check` decides whether this commit releases the
group and verifies everything publishing would reject, before anything is tagged; `publish` then
publishes from the tagged commit.

**Usage:**
```yaml
- id: check
  uses: thruputchain/actions/crates-io-publish@<commit-sha>
  with:
    mode: check
    packages: my-crate-macros my-crate
    bootstrap-token: ${{ secrets.CRATES_IO_BOOTSTRAP_TOKEN }}
- id: tag
  if: steps.check.outputs.release == 'true'
  uses: thruputchain/actions/cargo-release-tag@<commit-sha>
  with:
    packages: my-crate-macros my-crate
    github-token: ${{ github.token }}
- if: steps.check.outputs.release == 'true'
  uses: thruputchain/actions/crates-io-publish@<commit-sha>
  with:
    mode: publish
    packages: my-crate-macros my-crate
    git-tag: ${{ steps.tag.outputs.tag }}
    bootstrap-token: ${{ secrets.CRATES_IO_BOOTSTRAP_TOKEN }}
```

The job needs `permissions: { contents: write, id-token: write }`.

See [crates-io-publish/README.md](./crates-io-publish/README.md) for a full release workflow.

### semver.sh

Not an action: the single definition of the semver grammar the publish and yank actions accept
(`X.Y.Z` with an optional pre-release suffix, no build metadata). `cargo-publish/validate-tag.sh` and
`cargo-yank/validate-version.sh` both build their pattern from it, so a version that can be published
can always also be yanked. Each has its own test script; run both after changing the grammar:

```bash
bash cargo-publish/test_validate_tag.sh
bash cargo-yank/test_validate_version.sh
```

## Reusable Workflows

Called as a job with `uses:` (not as a step). Each file's header comment shows the call.

### workflow-lint

Runs actionlint (with shellcheck and pyflakes), then zizmor, over the caller's workflows and
action definitions. Optionally shellchecks tracked `*.sh` files and runs an advisory zizmor
pedantic pass. Requires a Linux x86-64 runner. `python3 test/test_workflow_lint.py`
tests its check steps offline.

```yaml
jobs:
  workflow-lint:
    permissions:
      contents: read
    uses: thruputchain/actions/.github/workflows/workflow-lint.yml@<commit-sha>
```

### rust-dependency-policy

Runs `cargo deny check` against the caller's `deny.toml`, and the cooldown check: all five by
default, or the subset given in `checks` (`advisories`, `bans`, `licenses`, `sources`,
`cooldown`).

The cooldown check runs
[cargo-cooldown-check](https://github.com/NomicFoundation/cargo-cooldown-check) in each
workspace checked. It installs the release binary named by `TOOL_COOLDOWN_CHECK_VERSION`,
verified against `TOOL_COOLDOWN_CHECK_SHA256`; the binary is Linux x86-64 and needs glibc 2.39 or
later (Ubuntu 24.04 or later). It fails when the lockfile
takes a crate release younger than that workspace's `.cargo/cooldown.toml` allows, when the
lockfile is stale, or when the policy file is missing. Exceptions go in
`.cargo/cooldown-allowlist.toml`.

These checks don't build anything, and build jobs declare `needs:
dependency-policy` to check dependencies before they do.

Takes an optional private registry name and token, and an optional GitHub App
for private git dependencies under the caller's owner: `git-app-id` and the
`git-app-private-key` secret, with the repositories of the dependencies and of
their submodules in `git-repositories`. The App's installation must cover those
repositories; the token reads only them. `python3
test/test_rust_dependency_policy.py` tests that input check and
URL rewrite, the workspaces checked and the choice of checks offline.

The root workspace is always checked. To check other workspaces with their own lockfiles,
list their manifests in `manifest-paths`; the root `deny.toml` applies to each:

```yaml
    with:
      manifest-paths: tools/runner/Cargo.toml
```

A repository whose Rust workspace is not at its root names that directory in
`working-directory`. The workspace there is checked instead of the root one, its `deny.toml`
applies, and `manifest-paths` are relative to it:

```yaml
    with:
      working-directory: native/rust
```

A workspace with members inside a submodule names those submodules in `submodules` (paths from the
repository root; public only, since they are fetched without credentials). One whose manifest needs
nightly cargo, such as for `cargo-features`, names a nightly in `toolchain`; the workflow installs it
with the minimal profile if the runner lacks it:

```yaml
    with:
      working-directory: contracts
      submodules: contracts/vendor/test-contracts
      toolchain: nightly-2026-05-01
```

```yaml
jobs:
  dependency-policy:
    permissions:
      contents: read
    uses: thruputchain/actions/.github/workflows/rust-dependency-policy.yml@<commit-sha>
```

### rust-audit

A repository's whole scheduled advisory scan in one call: runs `rust-dependency-policy` with
`checks: advisories` and, if that fails, `rust-advisory-issue`. It takes the scan's inputs and
secrets (all but `checks` and the cooldown ones) and `issue-title`, and passes them on. Grant the
calling job `issues: write`; only the issue-filing job inside uses it. `python3
test/test_rust_audit.py` checks offline that its inputs stay in step with the two
workflows it calls.

```yaml
name: Rust dependency audit

on:
  schedule:
    - cron: '0 8 * * *' # daily at 08:00 UTC
  workflow_dispatch: {}

permissions:
  contents: read

jobs:
  audit:
    permissions:
      contents: read
      issues: write
    uses: thruputchain/actions/.github/workflows/rust-audit.yml@<commit-sha>
```

### rust-advisory-issue

Files (or comments on) a tracking issue when a scheduled advisory scan fails. `rust-audit` pairs it
with the scan for you; to do it by hand, call it as a job that runs on the scan's failure; the job
needs `issues: write`. Pass the scan's `working-directory` too, if it has one, so the issue's
reproduction command runs there.

```yaml
jobs:
  scan:
    permissions:
      contents: read
    uses: thruputchain/actions/.github/workflows/rust-dependency-policy.yml@<commit-sha>
    with: { checks: advisories }
  notify:
    needs: scan
    if: failure()
    permissions:
      contents: read
      issues: write
    uses: thruputchain/actions/.github/workflows/rust-advisory-issue.yml@<commit-sha>
```

## License

Licensed under the Apache License, Version 2.0 ([LICENSE](LICENSE) or http://www.apache.org/licenses/LICENSE-2.0).

## Contribution

Unless you explicitly state otherwise, any contribution intentionally submitted for inclusion in the work by you, as defined in the Apache-2.0 license, shall be licensed as above, without any additional terms or conditions.
