#!/usr/bin/env bash
# Read changed paths on stdin and print the ones that are not documentation (issue #51).
# The CI skips the pipeline jobs of a PR into homolog when nothing is printed.
#
# Documentation: docs/, LICENSE, .github/ISSUE_TEMPLATE/ and any *.md file, EXCEPT a .md
# under a src/ directory: those ship with a package and can be read at run time (the
# agents' prompts in packages/*/src/**/prompts/*.md), so they count as code. Review this
# rule if a .md outside src/ is ever loaded at run time.
set -euo pipefail

awk '
    /(^|\/)src\// { print; next }
    /^docs\// || /^LICENSE$/ || /^\.github\/ISSUE_TEMPLATE\// || /\.md$/ { next }
    NF { print }
'
