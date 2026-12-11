#!/usr/bin/env bash
# The zizmor check: zizmor's audits on the workflows and on every tracked
# action definition, then an advisory pedantic pass when asked.
#
# Run by the workflow-lint workflow through ./action.yml, and by habitrail on
# developers' machines, at the commit a repository pins. Its environment
# variables are an interface: each caller input of the workflow is the
# upper-cased variable of the same name, and an unset or empty one takes the
# default below.
#
#   RUN_ZIZMOR  `false` to skip zizmor (default true)
#   PEDANTIC    `true` for the advisory pedantic pass (default true)
#   GH_TOKEN    zizmor's token for its online audits; locally, leave it unset
#               (an empty one makes zizmor fail)
#
# It needs zizmor and python3 on PATH, and runs from the repository root.
#
# It keeps to bash 3.2 and POSIX tools, since it runs on macOS too: no
# mapfile. Bash before 4.4 calls an empty array unbound under set -u, so
# arrays that may be empty are expanded as ${a[@]+"${a[@]}"} and tested with
# [ -n "${a[*]+set}" ], never with "${a[@]}" or ${#a[@]}.

set -euo pipefail

here="$(dirname -- "$0")"
RUN_ZIZMOR="${RUN_ZIZMOR:-true}"
PEDANTIC="${PEDANTIC:-true}"
[ -n "${GH_TOKEN:-}" ] || unset GH_TOKEN

if [ "$RUN_ZIZMOR" != "true" ]; then
  echo "::notice::zizmor skipped (run-zizmor=false); run it locally before merging workflow changes"
  exit 0
fi

# zizmor gets explicit paths, not a directory to walk: a walk
# honours .gitignore and, unlike git, does not exempt tracked
# files -- and a repo that ignores a bare `actions/` (which
# matches `.github/actions/` at any depth) would hide its local
# action definitions. Discovery is git
# ls-files so definitions are found wherever they live, in either
# spelling.
zizmor_inputs=(.github/workflows/)
while IFS= read -r f; do
  zizmor_inputs+=("$f")
done < <(git ls-files | grep -E '(^|/)action\.ya?ml$' || true)
printf 'zizmor input: %s\n' "${zizmor_inputs[@]}"

# Run the full audit set. Five audits read a referenced repository:
# impostor-commit, stale-action-refs and ref-version-mismatch for hash
# pins, ref-confusion for tag pins, and known-vulnerable-actions,
# which lists the repository's tags. If that repository is private
# and this token cannot read it, they abort the whole run with 403
# instead of reporting findings.
#
# Fall back to running without those five, loudly, so a missing,
# expired or revoked token costs coverage rather than breaking CI.
# The match needs both halves: the run must have died in one of the
# five audits we are prepared to drop, AND for want of access. A
# real finding or any other error still fails the job. Note the
# terminal message varies with the token -- a PAT that cannot see
# the repo surfaces the raw 403 on git-upload-pack, while
# github.token gets zizmor's own "no access" wording -- so match
# several. If zizmor changes all of them the match stops working
# and CI fails, which is the safe direction.
zcfg=()
if out="$(zizmor --no-progress "${zizmor_inputs[@]}" 2>&1)"; then
  printf '%s\n' "$out"
elif printf '%s' "$out" | grep -qE "'(impostor-commit|stale-action-refs|ref-version-mismatch|ref-confusion|known-vulnerable-actions)' audit failed" &&
     printf '%s' "$out" | grep -qE 'no access|403 Forbidden|401 Unauthorized|git-upload-pack'; then
  echo "::warning::zizmor could not read a referenced private repository, so impostor-commit, stale-action-refs, ref-version-mismatch, ref-confusion and known-vulnerable-actions were skipped. Supply a lint-token with Contents: read on that repository to restore them."
  fallback="$(mktemp)"
  python3 -I "$here/fallback_config.py" "$fallback"
  zcfg=(--config "$fallback")
  zizmor --no-progress ${zcfg[@]+"${zcfg[@]}"} "${zizmor_inputs[@]}"
else
  printf '%s\n' "$out"
  exit 1
fi

if [ "$PEDANTIC" = "true" ]; then
  echo "--- pedantic pass (advisory only) ---"
  zizmor --no-progress ${zcfg[@]+"${zcfg[@]}"} --persona=pedantic "${zizmor_inputs[@]}" || true
fi
