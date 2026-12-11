#!/usr/bin/env bash
#
# The dependency policy check: cargo-deny's checks and the cooldown check, on
# the workspace in WORKING_DIRECTORY and those in MANIFEST_PATHS.
#
# Run by the rust-dependency-policy workflow through ./action.yml, and by
# a tool on developers' machines, at the commit a repository pins. Its
# environment variables are an interface: each caller input of the workflow
# is the upper-cased variable of the same name (`manifest-paths` ->
# MANIFEST_PATHS), and an unset or empty one takes the default below.
#
#   CHECKS             cargo-deny checks and/or `cooldown`; empty runs all
#   WORKING_DIRECTORY  the main workspace and its deny.toml (default .)
#   MANIFEST_PATHS     more workspaces, relative to WORKING_DIRECTORY
#   TOOLCHAIN          RUSTUP_TOOLCHAIN for cargo (default stable)
#   REGISTRY_NAME      a private registry, with REGISTRY_TOKEN
#   GIT_TOKEN          read access to GIT_OWNER's private git dependencies
#
# It needs cargo-deny, and for the cooldown check cargo-cooldown-check, on
# PATH. It runs from the repository root.
#
# It keeps to bash 3.2 and POSIX tools, since it runs on macOS too. Bash
# before 4.4 calls an empty array unbound under set -u, so arrays that may be
# empty are expanded as ${a[@]+"${a[@]}"} and tested with [ -n "${a[*]+set}" ],
# never with "${a[@]}" or ${#a[@]}.

set -euo pipefail

CHECKS="${CHECKS:-}"
WORKING_DIRECTORY="${WORKING_DIRECTORY:-.}"
MANIFEST_PATHS="${MANIFEST_PATHS:-}"
REGISTRY_NAME="${REGISTRY_NAME:-}"
REGISTRY_TOKEN="${REGISTRY_TOKEN:-}"
GIT_TOKEN="${GIT_TOKEN:-}"
GIT_OWNER="${GIT_OWNER:-}"
export RUSTUP_TOOLCHAIN="${TOOLCHAIN:-stable}"

if [ -n "$GIT_TOKEN" ] && [ -z "$GIT_OWNER" ]; then
  echo "::error::GIT_TOKEN is set but GIT_OWNER is empty"
  exit 1
fi

# Exported inside this script rather than written to GITHUB_ENV, so
# the credential does not outlive the command that needs it. cargo
# reads CARGO_REGISTRIES_<NAME>_TOKEN, upper-cased, hyphens to
# underscores.
if [ -n "$REGISTRY_NAME" ]; then
  if [ -z "$REGISTRY_TOKEN" ]; then
    echo "::error::registry-name is set but the registry-token secret is empty"
    exit 1
  fi
  suffix="$(printf '%s' "$REGISTRY_NAME" | tr '[:lower:]-' '[:upper:]_')"
  export "CARGO_REGISTRIES_${suffix}_TOKEN=$REGISTRY_TOKEN"
  export CARGO_REGISTRY_GLOBAL_CREDENTIAL_PROVIDERS="cargo:token"
fi

# Git dependencies and their submodules under the caller's owner
# are fetched over HTTPS with the App token, whether they are named
# by ssh://, scp-style (a submodule's git@github.com:) or https://
# URL; other URLs, such as the advisory database's, are left
# alone. Like the registry token, the rewrite lives only in this
# script's environment. The git CLI reads GIT_CONFIG_*; cargo's
# built-in git transport does not, hence git-fetch-with-cli.
# Cargo.lock keeps the manifest's URLs, so deny.toml's allow-git
# still matches them.
if [ -n "$GIT_TOKEN" ]; then
  export CARGO_NET_GIT_FETCH_WITH_CLI=true
  rewrite="url.https://x-access-token:${GIT_TOKEN}@github.com/${GIT_OWNER}/.insteadOf"
  export GIT_CONFIG_COUNT=3
  export GIT_CONFIG_KEY_0="$rewrite"
  export GIT_CONFIG_VALUE_0="ssh://git@github.com/${GIT_OWNER}/"
  export GIT_CONFIG_KEY_1="$rewrite"
  export GIT_CONFIG_VALUE_1="git@github.com:${GIT_OWNER}/"
  export GIT_CONFIG_KEY_2="$rewrite"
  export GIT_CONFIG_VALUE_2="https://github.com/${GIT_OWNER}/"
fi

# Manifests and deny.toml resolve against the working directory;
# annotations name each manifest from the repository root.
cd -- "$WORKING_DIRECTORY"
prefix="${WORKING_DIRECTORY%/}/"
prefix="${prefix#./}"

# `cooldown` is ours; the rest go to cargo-deny. No checks named
# means all of them, and an empty list is how cargo-deny runs every
# check of its own.
requested=()
read -r -d '' -a requested <<< "$CHECKS" || true
deny_checks=()
run_deny=true
run_cooldown=false
[ -z "${requested[*]+set}" ] && run_cooldown=true
for check in ${requested[@]+"${requested[@]}"}; do
  case "$check" in
    cooldown) run_cooldown=true ;;
    *) deny_checks+=("$check") ;;
  esac
done
[ -n "${requested[*]+set}" ] && [ -z "${deny_checks[*]+set}" ] && run_deny=false

extra=()
read -r -d '' -a extra <<< "$MANIFEST_PATHS" || true
manifests=(Cargo.toml)
for manifest in ${extra[@]+"${extra[@]}"}; do
  case "$manifest" in
    Cargo.toml | ./Cargo.toml) ;;
    *) manifests+=("$manifest") ;;
  esac
done
status=0
# Graph flags must precede the subcommand; cargo-deny rejects them
# after it.
if "$run_deny"; then
  for manifest in "${manifests[@]}"; do
    echo "::group::$prefix$manifest"
    if ! cargo deny --manifest-path "$manifest" --all-features \
        --config "deny.toml" \
        --locked check ${deny_checks[@]+"${deny_checks[@]}"}; then
      echo "::error file=$prefix$manifest::dependency policy check failed"
      status=1
    fi
    echo "::endgroup::"
  done
fi

# cargo-cooldown-check reads its policy from the workspace root and
# resolves with a plain `cargo metadata`, which would quietly
# re-resolve a stale lockfile before checking it; `--locked` fails
# on one instead. Neither runs build scripts or proc macros.
if "$run_cooldown"; then
  for manifest in "${manifests[@]}"; do
    dir="$(dirname -- "$manifest")"
    policy="$prefix$dir/.cargo/cooldown.toml"
    policy="${policy//\/.\///}"
    policy="${policy#./}"
    echo "::group::cooldown: $prefix$manifest"
    if [ ! -f "$dir/.cargo/cooldown.toml" ]; then
      echo "::error file=$prefix$manifest::no $policy, so the cooldown policy cannot be checked"
      status=1
    elif ! (cd -- "$dir" &&
        cargo metadata --locked --format-version 1 >/dev/null &&
        cargo cooldown-check); then
      echo "::error file=$prefix$manifest::dependency cooldown check failed"
      status=1
    fi
    echo "::endgroup::"
  done
fi
exit "$status"
