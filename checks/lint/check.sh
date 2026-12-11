#!/usr/bin/env bash
#
# The lint check: pyflakes on tracked Python files, shellcheck on tracked
# shell scripts when asked, and actionlint (with pyflakes) on the workflows.
#
# Run by the workflow-lint workflow through ./action.yml, and by a tool on
# developers' machines, at the commit a repository pins. Its environment
# variables are an interface: each caller input of the workflow is the
# upper-cased variable of the same name, and an unset or empty one takes the
# default below.
#
#   SHELLCHECK_SCRIPTS  `true` to shellcheck tracked *.sh files (default false)
#
# It needs python3 with pyflakes, a pyflakes executable, shellcheck and
# actionlint on PATH, and runs from the repository root.
#
# It keeps to bash 3.2 and POSIX tools, since it runs on macOS too: no
# mapfile. Bash before 4.4 calls an empty array unbound under set -u, so
# arrays that may be empty are expanded as ${a[@]+"${a[@]}"} and tested with
# [ -n "${a[*]+set}" ], never with "${a[@]}" or ${#a[@]}.

set -euo pipefail

SHELLCHECK_SCRIPTS="${SHELLCHECK_SCRIPTS:-false}"

# pyflakes only reaches steps declaring `shell: python`, so helper
# scripts invoked from a bash run: block are invisible to
# actionlint. Lint them directly, in module form so no console
# script need exist. -I keeps the checkout (the working directory)
# off sys.path, so a module planted there cannot be imported.
py_files=()
while IFS= read -r f; do py_files+=("$f"); done < <(git ls-files '*.py')
if [ -n "${py_files[*]+set}" ]; then
  printf 'pyflakes: %s\n' "${py_files[@]}"
  python3 -I -m pyflakes "${py_files[@]}"
else
  echo "pyflakes: no python files"
fi

if [ "$SHELLCHECK_SCRIPTS" = "true" ]; then
  sh_files=()
  while IFS= read -r f; do sh_files+=("$f"); done < <(git ls-files '*.sh')
  if [ -n "${sh_files[*]+set}" ]; then
    printf 'shellcheck: %s\n' "${sh_files[@]}"
    shellcheck -x --severity=warning "${sh_files[@]}"
  fi
fi

# No `|| true`: if this does not resolve the assignment fails under
# `set -e`. An empty -pyflakes would disable Python analysis
# silently.
pyflakes_bin="$(command -v pyflakes)"
actionlint -color -pyflakes "$pyflakes_bin"
