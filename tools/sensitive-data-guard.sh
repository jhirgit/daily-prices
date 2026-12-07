#!/bin/sh
# Pre-commit guard for the PUBLIC jhirgit/daily-prices repo.
#
# WHY THIS IS NOT jr-dash's tools/sensitive-data-guard.sh. That script was read
# and deliberately not copied: almost all of it is PATH rules for files that do
# not exist in this repo (book.json, book-positions.json, brief.json,
# deploy-jr-dash/state/*, anchor-*.json, statement PDFs, transaction exports),
# and its one prose rule shells out to tools/check-position-data.js, a jr-dash
# script. Copied verbatim it would look like a guard and check almost nothing --
# the #85 failure mode, a check that cannot see its input and says so by not
# saying anything.
#
# This repo's exposure is different and narrower. It is PUBLIC and it holds
# prices, coverage lists and generated payloads. The rule-#18 hazard here is a
# MEMBERSHIP or position fact arriving as PROSE in a comment, a header or a
# README -- which is exactly how `# HELD` / `# REST` / `# FLAT` sat in
# regime.py's coverage pool, in public history, from 2026-08-24 to 2026-09-13.
#
# Install (hooks are shared across all worktrees of this repo). The hook is a THIN
# CALL to this file, never a copy: a copied hook fell behind the script (found
# 2026-12-04: the installed copy still had the pre-C-05 word list and no R filter).
#   printf '#!/bin/sh\nexec sh "$(git rev-parse --show-toplevel)/tools/sensitive-data-guard.sh"\n' \
#     > "$(git rev-parse --git-common-dir)/hooks/pre-commit"
#   chmod +x "$(git rev-parse --git-common-dir)/hooks/pre-commit"
# Words that must stay private go in <git-common-dir>/sensitive-words (see below).
#
# Override, only when you are certain a match is a false positive:
#   ALLOW_SENSITIVE=1 git commit ...

set -u
# The pathspecs below are relative to the top of the work tree (a hook runs there; a
# hand run from a subdirectory used to scan only that subdirectory, M2 control).
# Fourth review D9: `cd "$(...)"` with a failed rev-parse ran `cd ""`, which succeeds, so
# the `|| exit 1` never fired. The top is checked before the cd.
top=$(git rev-parse --show-toplevel) && [ -n "$top" ] && cd "$top" || exit 1

# Added lines only. Diff-scoped so a NEW leak is caught without tripping on the
# pre-existing prose that legitimately names these words to DISCLAIM them
# (options_flow.py's "No holding, weight, basis, custodian or account data
# touches this file", README.md on why the options source is not the broker's API).
# R is in the filter (review 2026-12-04): a renamed file with lines appended was dropped
# whole by ACM. With rename detection the appended lines are what shows; without it the
# rename is a delete plus an add and the whole new file is scanned. Either way it is seen.
# One diff over the tree (not one per name), so a quoted non-ASCII name cannot empty it;
# test_sensitive_guard.py holds both shapes.
# Review F (2026-12-07), three more fail-open shapes closed:
#   - T is in the filter: a symlink turned into a file carrying the leak was dropped;
#   - --text --no-textconv --no-ext-diff: a NUL byte, a committed `-diff`/`binary` attribute,
#     a textconv driver or a configured diff.external replaced the patch with "Binary files
#     differ" (or another program's output) and nothing was scanned;
#   - the headers are dropped by PARSING, not by prefix: from each "diff --git" line to the
#     first "@@" is header, every "+" line after it is content. An added line whose own text
#     starts "++" shows as "+++..." and grep -v '^+++' used to throw it away.
# Third review M2 (2026-12-07): every config that changes what `git diff` prints is set
# on the command line, so a user or system setting cannot change the shape awk parses:
#   colour (color.ui / color.diff = always put an escape before every "+" and the guard
#   passed a plain leak) -> --no-color and color.*=never; the pager -> --no-pager;
#   prefixes (diff.noprefix, diff.mnemonicPrefix, diff.srcPrefix/dstPrefix) -> pinned;
#   diff.relative (limits the diff to the current directory) -> --no-relative;
#   diff.renames -> --find-renames (a rename shows its appended lines); core.quotePath ->
#   false; diff.external and textconv -> --no-ext-diff --no-textconv; -U0 beats
#   diff.context. test_sensitive_guard.py has a control per setting.
added=$(git --no-pager -c core.quotePath=false -c color.ui=never -c color.diff=never \
          -c diff.noprefix=false -c diff.mnemonicPrefix=false -c diff.srcPrefix=a/ -c diff.dstPrefix=b/ \
          -c diff.relative=false -c diff.renames=true -c core.pager=cat \
          diff --cached -U0 --text --no-textconv --no-ext-diff --no-color --no-relative \
          --find-renames --src-prefix=a/ --dst-prefix=b/ \
          --diff-filter=ACMRT -- \
          . ':(exclude)tools/sensitive-data-guard.sh' \
        | awk 'BEGIN{h=1} /^diff --git /{h=1; next} /^@@/{h=0; next} h==0 && /^\+/{print}')

# The local-only word list (below) is checked BEFORE anything else, so a broken file is
# said at the very next commit, whatever that commit adds (review G).
xf="$(git rev-parse --git-common-dir 2>/dev/null)/sensitive-words"
xre=""
if [ -f "$xf" ]; then
  # THE FILE'S RULES (third review M4, 2026-12-07). One extended regex per line.
  #   - A UTF-8 byte-order mark at the start (Notepad writes one) is removed; CRs are
  #     removed (a CRLF file would put a CR inside the last alternative on a Linux grep).
  #   - Leading and trailing spaces/tabs on a line are removed.
  #   - A line whose first non-blank character is # is a comment; blank lines are ignored.
  #   - There are NO inline comments: "word # note" would be the regex "word # note", which
  #     matches almost nothing, so a line with a blank followed by # BLOCKS the commit.
  #   - A line that is not a valid extended regex, or that matches an empty line (it would
  #     match everything), BLOCKS the commit.
  # Never printed: counts and exit codes only.
  bom=$(printf '\357\273\277')
  # Fourth review D11: every leading BOM, not just the first (a doubled one hid line 1).
  xlines=$(sed "1s/^\($bom\)*//" "$xf" | tr -d '\r' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' \
           | grep -v '^#' | grep -v '^$')
  xbad=0
  if [ -n "$xlines" ]; then
    xbad=$(printf '%s\n' "$xlines" | while IFS= read -r xl; do
             printf '' | grep -iE -- "$xl" >/dev/null 2>&1
             if [ $? -eq 2 ]; then echo x; continue; fi
             printf '\n' | grep -iE -- "$xl" >/dev/null 2>&1 && { echo x; continue; }
             case "$xl" in *[[:space:]]#*) echo x ;; esac
           done | grep -c x)
    xre=$(printf '%s\n' "$xlines" | tr '\n' '|' | sed 's/|$//')
    if [ "$xbad" -eq 0 ]; then
      printf '' | grep -iE -- "($xre)" >/dev/null 2>&1
      [ $? -eq 2 ] && xbad=1
    fi
  fi
  if [ "$xbad" -ne 0 ]; then
    echo ""
    echo "  x BLOCKED: $xbad line(s) of the local word list (<git-common-dir>/sensitive-words)"
    echo "    are not valid extended regular expressions, match an empty line, or carry an inline"
    echo "    ' #' comment, so the list would not do what it says."
    echo "    Fix the file (one extended regex per line; whole-line # comments and blank lines"
    echo "    are ignored; no inline comments)."
    echo "    Its contents are never printed here. ALLOW_SENSITIVE does not apply to this."
    echo ""
    exit 1
  fi
fi

[ -z "$added" ] && exit 0

hits=""

# Rule #18 in prose: one of the position words on the same added line as a
# FIGURE. The words are generic on purpose: this repo is PUBLIC, and a list
# that names particular firms says where the book is kept (C-05, 2026-11-07).
# rotation_members.py carries the same list; test_guard_words.py keeps the
# copies identical. The figure is what separates "no custodian data touches this file"
# (fine, and true) from "held 1,200 shares at a $38.10 basis" (never).
prose=$(printf '%s\n' "$added" \
        | grep -iE '(held|holdings?|cost basis|basis|custodian|broker|account|sleeve weight|book value|realized)' \
        | grep -E '\$[0-9]|[0-9][0-9,.]*[[:space:]]*(shares|%)|[0-9][0-9,.]*[kKmM][[:space:]]|[0-9][0-9,.]*[kKmM]$')
[ -n "$prose" ] && hits="$hits
  position facts in prose (rule #18):
$(printf '%s\n' "$prose" | sed 's/^/    /')"

# Local-only extra words, the same rule (a word and a figure on one added line). Words
# that must never be published -- the names of particular firms -- live in an untracked
# file inside the git dir, <git-common-dir>/sensitive-words, one extended regex per line
# (# comments allowed). Absent file: the generic list above is the whole rule. The file was
# read and validated at the top ($xre); an invalid line already blocked the commit there.
if [ -n "$xre" ]; then
  xprose=$(printf '%s\n' "$added" \
           | grep -iE -- "($xre)" 2>/dev/null \
           | grep -E '\$[0-9]|[0-9][0-9,.]*[[:space:]]*(shares|%)|[0-9][0-9,.]*[kKmM][[:space:]]|[0-9][0-9,.]*[kKmM]$')
  [ -n "$xprose" ] && hits="$hits
  position facts in prose (rule #18, local word list):
$(printf '%s\n' "$xprose" | sed 's/^/    /')"
fi

# Membership labels: the exact shape of the leak this hook was written for.
labels=$(printf '%s\n' "$added" \
         | grep -E '^\+[[:space:]]*[#/]+[[:space:]]*(HELD|REST|FLAT)[[:space:]]*$|Book tab|Book-tab|\bnot held\b')
[ -n "$labels" ] && hits="$hits
  book-membership label (which names are held is itself a position fact):
$(printf '%s\n' "$labels" | sed 's/^/    /')"

# Account numbers, SSNs and tokens, wherever they appear.
creds=$(printf '%s\n' "$added" \
        | grep -E '\b[0-9]{3}-[0-9]{5}\b|\b[0-9]{3}-[0-9]{2}-[0-9]{4}\b|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}')
[ -n "$creds" ] && hits="$hits
  account number / SSN / token:
$(printf '%s\n' "$creds" | sed 's/^/    /')"

[ -z "$hits" ] && exit 0

echo ""
echo "  x BLOCKED: this commit adds material that must never reach a PUBLIC repo."
printf '%s\n' "$hits"
echo ""
echo "  Rule #18: share counts, cost basis, custodians, book value, sleeve weights,"
echo "  entry dates -- and WHICH names are held -- live in Google Drive or a"
echo "  gitignored local file. Never in git, and least of all in this repo."
echo "  Unstage with:  git restore --staged <file>"
echo "  Genuine false positive:  ALLOW_SENSITIVE=1 git commit ..."
echo ""
[ "${ALLOW_SENSITIVE:-0}" = "1" ] && {
    echo "  ALLOW_SENSITIVE=1 set -- proceeding anyway."; echo ""; exit 0; }
exit 1
