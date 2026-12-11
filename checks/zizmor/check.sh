#!/usr/bin/env bash
# The zizmor check: zizmor's audits on the workflows and on every tracked
# action definition, then an advisory pedantic pass when asked.
#
# Run by the workflow-lint workflow through ./action.yml, and by a tool on
# developers' machines, at the commit a repository pins. Its environment
# variables are an interface: each caller input of the workflow is the
# upper-cased variable of the same name, and an unset or empty one takes the
# default below.
#
#   PEDANTIC    `true` for the advisory pedantic pass (default true)
#   GH_TOKEN    zizmor's token for its online audits; locally, leave it unset
#               (an empty one makes zizmor fail)
#
# It needs zizmor on PATH, and runs from the repository root.
#
# It keeps to bash 3.2 and POSIX tools, since it runs on macOS too: no
# mapfile. Bash before 4.4 calls an empty array unbound under set -u, so
# arrays that may be empty are expanded as ${a[@]+"${a[@]}"} and tested with
# [ -n "${a[*]+set}" ], never with "${a[@]}" or ${#a[@]}.

set -euo pipefail

PEDANTIC="${PEDANTIC:-true}"
[ -n "${GH_TOKEN:-}" ] || unset GH_TOKEN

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

zizmor --no-progress "${zizmor_inputs[@]}"

if [ "$PEDANTIC" = "true" ]; then
  echo "--- pedantic pass (advisory only) ---"
  zizmor --no-progress --persona=pedantic "${zizmor_inputs[@]}" || true
fi
