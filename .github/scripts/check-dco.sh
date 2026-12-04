#!/usr/bin/env bash
#
# The DCO check of a pull request (CONTRIBUTING.md, "The sign-off").
#
# Each commit between <base> and <head> must hold a Signed-off-by line with the
# e-mail address of its author. A merge commit is skipped: GitHub makes it, and its
# parents carry the work. The check reads only the git history, so it needs no token.
#
# Usage: check-dco.sh <base> <head>

set -euo pipefail

base="$1"
head="$2"
missing=0
count=0

for sha in $(git rev-list --no-merges "$base..$head"); do
  count=$((count + 1))
  author="$(git log -1 --format='%ae' "$sha")"
  found=0
  while IFS= read -r value; do
    # A value is "Name <address>". Compare the address as plain text, not as a pattern.
    case "$value" in
      *"<$author>") found=1 ;;
    esac
  done < <(git log -1 --format='%(trailers:key=Signed-off-by,valueonly)' "$sha")
  if [ "$found" -eq 0 ]; then
    missing=$((missing + 1))
    echo "No sign-off for <$author>: $(git log -1 --format='%h %s' "$sha")"
  fi
done

if [ "$missing" -gt 0 ]; then
  echo ""
  echo "$missing of $count commits have no Signed-off-by line with the author's address."
  echo "Sign off each commit with 'git commit -s'. To fix the commits of this branch,"
  echo "run 'git rebase --signoff <base branch>' and push again. See CONTRIBUTING.md."
  exit 1
fi
echo "OK: all $count commits have a sign-off."
