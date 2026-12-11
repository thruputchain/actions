"""Writes, to the path given, the repository's zizmor configuration with the
five audits that read referenced repositories disabled. check.sh falls back to
it when zizmor cannot read a referenced private repository.

Run from the repository root, with python3 -I so the checkout's modules are
never imported.
"""

import os
import re
import sys

SKIP = ("impostor-commit", "stale-action-refs", "ref-version-mismatch",
        "ref-confusion", "known-vulnerable-actions")
path = ".github/zizmor.yml"
src = open(path).read() if os.path.exists(path) else ""

# Drop any existing entry for these audits, whatever it says.
for a in SKIP:
    src = re.sub(r"^  {}:\n(?:    .*\n|\n(?=    ))*".format(re.escape(a)),
                 "", src, flags=re.M)

if "rules:" not in src:
    src = (src.rstrip("\n") + "\n\nrules:\n") if src.strip() else "rules:\n"
extra = "".join("  {}:\n    disable: true\n".format(a) for a in SKIP)
open(sys.argv[1], "w").write(src.rstrip("\n") + "\n" + extra)
