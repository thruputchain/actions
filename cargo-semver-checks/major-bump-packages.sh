#!/usr/bin/env bash
# Prints, one per line, the workspace packages whose version change since the
# baseline is a major one by cargo's semver rules: the left-most non-zero
# component of X.Y.Z changed (1.4.2 -> 2.0.0, 0.70.0 -> 0.71.0, 0.0.3 -> 0.0.4).
# A major release may break anything, so cargo-semver-checks skips every lint
# for such a package ("0 checks: 0 pass, N skip") -- but only after building
# the package's rustdoc JSON for both the baseline and the current tree. The
# action leaves these packages out instead, and skips the check outright when
# that leaves nothing to check.
#
# The rules mirror classify_minimum_semver_version_change in cargo-semver-checks
# 0.50.0 for X.Y.Z changes. Not listed, so the tool still classifies them
# itself: packages the baseline lacks (see new-packages.sh), and changes to
# only the pre-release part.
#
# The baseline is a git revision, or with --version a registry version that
# every package is compared against, as --baseline-version does.
#
# Usage: major-bump-packages.sh <manifest-path> <baseline-rev>
#        major-bump-packages.sh <manifest-path> --version <X.Y.Z>
# Run tests: bash cargo-semver-checks/test_new_packages.sh
set -euo pipefail
export LC_ALL=C

MANIFEST="$1"

versions() { # versions <manifest-path>: "<name> <version>" per package, by name
  cargo metadata --no-deps --format-version 1 --manifest-path "$1" \
    | jq -r '.packages[] | "\(.name) \(.version)"' | sort -u -k1,1
}

is_major() { # is_major <baseline-version> <current-version>
  local b c
  IFS=. read -r -a b <<<"${1%%[-+]*}"
  IFS=. read -r -a c <<<"${2%%[-+]*}"
  if [ "${b[0]}" != "${c[0]}" ]; then return 0; fi
  if [ "${c[0]}" = 0 ] && [ "${b[1]}" != "${c[1]}" ]; then return 0; fi
  if [ "${c[0]}" = 0 ] && [ "${c[1]}" = 0 ] && [ "${b[2]}" != "${c[2]}" ]; then return 0; fi
  return 1
}

CURRENT=$(versions "$MANIFEST")

if [ "${2:-}" = --version ]; then
  BASELINE=$(awk -v v="$3" '{ print $1, v }' <<<"$CURRENT")
else
  REV="$2"
  # Read the baseline's manifests as new-packages.sh does; see there for why.
  TOP=$(git -C "$(dirname "$MANIFEST")" rev-parse --show-toplevel)
  REL=$(git -C "$(dirname "$MANIFEST")" ls-files --full-name -- "$(basename "$MANIFEST")")
  if [ -z "$REL" ]; then
    echo "::error::$MANIFEST is not tracked by git, so it can't be compared with $REV" >&2
    exit 1
  fi
  # No workspace at the baseline: every package is new, and none is a bump.
  git -C "$TOP" cat-file -e "$REV:$REL" 2>/dev/null || exit 0
  TMP=$(mktemp -d)
  trap 'rm -rf "$TMP"' EXIT
  GIT_INDEX_FILE="$TMP/index" git -C "$TOP" read-tree "$REV"
  GIT_INDEX_FILE="$TMP/index" GIT_LFS_SKIP_SMUDGE=1 \
    git -C "$TOP" checkout-index --all --prefix="$TMP/tree/"
  if ! BASELINE=$(versions "$TMP/tree/$REL"); then
    echo "::error::cargo can't read the workspace at $REV, so its versions are unknown" >&2
    exit 1
  fi
fi

join <(echo "$CURRENT") <(echo "$BASELINE") | while read -r name current baseline; do
  if is_major "$baseline" "$current"; then echo "$name"; fi
done
