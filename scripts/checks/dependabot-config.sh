#!/usr/bin/env bash
# tool: yq
# order: 45
# class: generic
# Dependabot version updates: .github/dependabot.yml exists, has an update entry for the github-actions ecosystem that covers the
# directory / (`directory: /` or `directories` listing it), and no entry sets open-pull-requests-limit to 0 or ignores every dependency
# and every version (that would switch the updates off while the file looks present). It cannot see that Dependabot does not update container digests or the checksums of the toolchain manifest.
# The file is read from the working tree; the check takes no policy input from the configuration.
set -euo pipefail
# shellcheck source=../lib/gate-lib.sh source-path=SCRIPTDIR
. "$(dirname "${BASH_SOURCE[0]}")/../lib/gate-lib.sh"

readonly file=.github/dependabot.yml

mapfile -t files
if [[ ${#files[@]} -eq 0 ]]; then exit 77; fi
gate_require_tool yq

if [[ ! -f $file ]]; then
  printf '%s:1: missing; add the file with an update entry for the github-actions ecosystem\n' "$file"
  exit 1
fi

found=0
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
if ! yq -o=json '.' "$file" >"$tmp" 2>/dev/null; then
  printf '%s:1: not valid YAML\n' "$file"
  exit 1
fi

# `updates` must be a list; an entry counts when its package-ecosystem is exactly github-actions (a comment or another value does not)
# and it covers the repository root: `directory: /`, or `directories` that list `/`. An entry for another directory leaves the
# workflow pins in .github/workflows without updates.
count=$(yq '[(.updates // []) | select(tag == "!!seq") | .[] | select(tag == "!!map") | select(.["package-ecosystem"] == "github-actions") | select((.directory == "/") or ([(.directories // []) | select(tag == "!!seq") | .[] | select(. == "/")] | length > 0))] | length' "$file" 2>/dev/null || printf '0')
if [[ $count != [1-9]* ]]; then
  printf '%s:1: no update entry for the github-actions ecosystem that covers the directory /\n' "$file"
  found=1
fi

# open-pull-requests-limit: 0 in any entry, also written as "0".
while IFS= read -r line; do
  [[ $line =~ ^[0-9]+$ ]] || continue
  printf '%s:%s: open-pull-requests-limit is 0 (version updates are switched off)\n' "$file" "$line"
  found=1
done < <(yq '(.updates // []) | select(tag == "!!seq") | .[] | select(tag == "!!map") | .["open-pull-requests-limit"] | select(. != null and (. | tostring) == "0") | line' "$file" 2>/dev/null || true)

# An ignore rule for every dependency (`dependency-name: "*"`) switches the updates of that entry off when it has neither `update-types`
# nor `versions`, when its `update-types` hold all three semver kinds (major, minor and patch), or when its `versions` hold a catch-all
# entry (`*`, `>= 0`, `>=0`, `>= 0.0.0`). A rule that skips only some update types, or particular versions, is allowed. The name and the
# versions are matched as text: `==` in yq would read a star as a wildcard.
while IFS= read -r line; do
  [[ $line =~ ^[0-9]+$ ]] || continue
  printf '%s:%s: an ignore rule covers every dependency and every version (version updates are switched off)\n' "$file" "$line"
  found=1
done < <(yq '(.updates // []) | select(tag == "!!seq") | .[] | select(tag == "!!map") | (.ignore // []) | select(tag == "!!seq") | .[] | select(tag == "!!map")
  | select((.["dependency-name"] | tag == "!!str") and (.["dependency-name"] | test("^[*]$")))
  | select(
      (.["update-types"] == null and .versions == null)
      or (([(.["update-types"] // []) | select(tag == "!!seq") | .[] | select(. == "version-update:semver-major" or . == "version-update:semver-minor" or . == "version-update:semver-patch")] | unique | length) == 3)
      or (([(.versions // []) | select(tag == "!!seq") | .[] | select(tag == "!!str") | select(test("^([*]|>= ?0([.]0){0,2})$"))] | length) > 0)
    )
  | line' "$file" 2>/dev/null || true)
exit "$found"
