#!/usr/bin/env bash
# Quality gate: runs scripts/checks/*.sh over the tracked files. Entry point of the template gate.
# Never writes to the repository; needs no network and no credentials.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
CHECK_DIR="$ROOT/scripts/checks"
MAX_FINDINGS=20
# In GitHub Actions each finding is also written as an error annotation, at most this many per run: GitHub documents 10 error
# annotations per step, so this is that limit. stdout and the step summary stay complete. The one place of this number.
MAX_ANNOTATIONS=10

usage() {
  cat <<'USAGE'
Usage: scripts/quality-gate.sh [--list] [--only ID[,ID...]] [--skip ID[,ID...]]
                               [--base REF] [--strict] [--verbose]

  --list       print check IDs, the tool each needs, and its class
  --only/--skip  select checks (comma-separated, repeatable)
  --base REF   only files changed since the merge base with REF (default: all tracked files); REF is also the
               base commit that the checks read their policy inputs from (GATE_BASE_REF)
  --strict     a missing tool is an error (exit 3); CI always passes this
  --verbose    print every finding instead of the first 20 per check

A check sees every tracked file except the inputs of tests (tests/*/fixtures/); one that declares "# scope: all" in its header
sees those too (public-repo-hygiene: a token in a fixture is still a token).

Every check has a "# class:" header (generic, template, platform, or project) in its first 12 lines;
a missing or unknown class fails the gate (exit 1) before anything runs, also with --list.

Exit codes: 0 all selected checks passed, 1 a check failed or a check has no valid class,
            2 usage error, 3 --strict and a required tool is missing.
USAGE
  printf '\nWith GITHUB_ACTIONS=true each printed finding is also written as an error annotation: at most %d per run, shared\n' "$MAX_ANNOTATIONS"
  printf 'round-robin over the failed checks, then one warning that says how many were left out. Elsewhere nothing is added.\n'
}

usage_error() {
  printf 'quality-gate: %s\n' "$1" >&2
  usage >&2
  exit 2
}

LIST=0 STRICT=0 VERBOSE=0 BASE=''
ONLY=() SKIP=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --list) LIST=1 ;;
    --strict) STRICT=1 ;;
    --verbose) VERBOSE=1 ;;
    --only | --skip | --base)
      [[ $# -ge 2 && -n $2 ]] || usage_error "$1 needs a value"
      case $1 in
        --only) IFS=, read -r -a _ids <<<"$2" && ONLY+=("${_ids[@]}") ;;
        --skip) IFS=, read -r -a _ids <<<"$2" && SKIP+=("${_ids[@]}") ;;
        --base) BASE=$2 ;;
      esac
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *) usage_error "unknown argument: $1" ;;
  esac
  shift
done

# header FILE KEY: value of a "# KEY: value" line in the first 12 lines of a check.
header() { awk -v k="$2" 'NR<=12 && $1=="#" && $2==k":" {print $3; exit}' "$1"; }

# Discover checks, ordered by their "# order:" header.
IDS=() TOOLS=() CLASSES=() SCOPES=()
while read -r _ id tool class scope; do
  IDS+=("$id")
  TOOLS+=("$tool")
  CLASSES+=("$class")
  SCOPES+=("$scope")
done < <(
  for f in "$CHECK_DIR"/*.sh; do
    [[ -e $f ]] || continue
    id=$(basename "$f" .sh)
    printf '%s %s %s %s %s\n' "$(header "$f" order || true)" "$id" "$(header "$f" tool || true)" "$(header "$f" class || true)" "$(header "$f" scope || true)"
  done | awk '{ printf "%s %s %s %s %s\n", ($1 == "" ? 999 : $1), $2, ($3 == "" ? "none" : $3), ($4 == "" ? "-" : $4), ($5 == "" ? "default" : $5) }' | LC_ALL=C sort -k1,1n -k2,2
)

# The class of every check is one of four. A check without one fails the gate.
BAD_CLASS=0
for i in "${!IDS[@]}"; do
  case ${CLASSES[$i]} in
    generic | template | platform | project) ;;
    -)
      printf 'quality-gate: %s: has no "# class:" header in its first 12 lines (generic, template, platform, or project)\n' "${IDS[$i]}" >&2
      BAD_CLASS=1
      ;;
    *)
      printf 'quality-gate: %s: unknown class "%s" (expected generic, template, platform, or project)\n' "${IDS[$i]}" "${CLASSES[$i]}" | LC_ALL=C sed -e 's/[[:cntrl:]]//g' -e 's/::/: :/g' >&2
      BAD_CLASS=1
      ;;
  esac
  case ${SCOPES[$i]} in
    default | all) ;;
    *)
      printf 'quality-gate: %s: unknown scope "%s" (expected all, or no scope header)\n' "${IDS[$i]}" "${SCOPES[$i]}" | LC_ALL=C sed -e 's/[[:cntrl:]]//g' -e 's/::/: :/g' >&2
      BAD_CLASS=1
      ;;
  esac
done
if [[ $BAD_CLASS -eq 1 ]]; then exit 1; fi

if [[ $LIST -eq 1 ]]; then
  for i in "${!IDS[@]}"; do printf '%-26s %-18s %s\n' "${IDS[$i]}" "${TOOLS[$i]}" "${CLASSES[$i]}"; done
  exit 0
fi

known() {
  local i
  for i in "${IDS[@]}"; do
    if [[ $i == "$1" ]]; then return 0; fi
  done
  return 1
}
for i in "${ONLY[@]}" "${SKIP[@]}"; do
  known "$i" || usage_error "unknown check id: $i (see --list)"
done
listed() { # listed ID ARRAY-ELEMENTS...
  local id=$1 e
  shift
  for e in "$@"; do
    if [[ $e == "$id" ]]; then return 0; fi
  done
  return 1
}

# File list: tracked files (or changed since BASE), regular files only. Fixtures under tests/*/fixtures/ are inputs to the
# tests, not repository content: the checks do not see them, except a check that declares "# scope: all".
git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1 || usage_error "not a git work tree: $ROOT"
FILES=() ALL_FILES=()
if [[ -n $BASE ]]; then
  merge_base=$(git -C "$ROOT" merge-base "$BASE" HEAD 2>/dev/null) || usage_error "cannot resolve --base $BASE"
  # The policy inputs of the checks are read from this commit, not from the head that is being judged.
  GATE_BASE_REF=$(git -C "$ROOT" rev-parse --verify --quiet "$BASE^{commit}") || usage_error "cannot resolve --base $BASE"
  export GATE_BASE_REF
  list_cmd=(git -C "$ROOT" -c core.quotepath=off diff --name-only --no-ext-diff --diff-filter=ACMR -z "$merge_base" --)
else
  list_cmd=(git -C "$ROOT" -c core.quotepath=off ls-files -z)
fi
while IFS= read -r -d '' path; do
  case $path in *$'\n'*) continue ;; esac
  if [[ -f $ROOT/$path ]]; then
    ALL_FILES+=("$path")
    case $path in tests/*/fixtures/*) ;; *) FILES+=("$path") ;; esac
  fi
done < <("${list_cmd[@]}")

emit_files() { # emit_files SCOPE
  if [[ $1 == all ]]; then
    if [[ ${#ALL_FILES[@]} -gt 0 ]]; then printf '%s\n' "${ALL_FILES[@]}"; fi
  elif [[ ${#FILES[@]} -gt 0 ]]; then
    printf '%s\n' "${FILES[@]}"
  fi
}

# Findings are untrusted text (paths, tool messages): drop control characters and neutralise
# the "::" sequence (repeatedly, so ":::" leaves none) so a finding cannot forge a GitHub Actions workflow command.
sanitize() { LC_ALL=C sed -e 's/[[:cntrl:]]//g' -e ':again' -e 's/::/: :/g' -e 't again'; }

# Annotations (GitHub Actions only). A finding is already sanitized: no control character, no "::". The workflow-command escapes
# are still applied, so the text cannot change what the runner reads: "%" first, then CR and LF; in a property also ":" and ",".
escape_data() {
  local s=$1
  s=${s//'%'/'%25'}
  s=${s//$'\r'/'%0D'}
  s=${s//$'\n'/'%0A'}
  printf '%s' "$s"
}
escape_property() {
  local s
  s=$(escape_data "$1")
  s=${s//':'/'%3A'}
  s=${s//','/'%2C'}
  printf '%s' "$s"
}
ANNOTATING=0
if [[ ${GITHUB_ACTIONS:-} == true ]]; then ANNOTATING=1; fi
UNANNOTATED=0
ANN_OWNER=() ANN_TEXT=() # the findings that were printed, with the number of the failed check they belong to
ANN_CHECKS=0
# A line number starts at 1 (a "0" is no location): such a finding is annotated without file and line.
location_re='^([^:]+):([1-9][0-9]{0,8}): '
# annotation FINDING: the whole finding is the message; "<path>:<n>: " at its start also sets file and line.
annotation() {
  if [[ $1 =~ $location_re ]]; then
    printf '::error file=%s,line=%s::%s\n' "$(escape_property "${BASH_REMATCH[1]}")" "${BASH_REMATCH[2]}" "$(escape_data "$1")"
  else
    printf '::error::%s\n' "$(escape_data "$1")"
  fi
}
# emit_annotations: at most MAX_ANNOTATIONS findings, chosen round-robin over the failed checks (every check that has a finding
# gets one before any check gets a second, so a noisy early check cannot starve a later one) and written in printed order.
emit_annotations() {
  local o t budget=$MAX_ANNOTATIONS progressed=1
  local -a count=() allowed=() seen=()
  for ((o = 0; o < ANN_CHECKS; o++)); do count[o]=0 allowed[o]=0 seen[o]=0; done
  for o in "${ANN_OWNER[@]}"; do count[o]=$((count[o] + 1)); done
  while [[ $budget -gt 0 && $progressed -eq 1 ]]; do
    progressed=0
    for ((o = 0; o < ANN_CHECKS && budget > 0; o++)); do
      if [[ ${allowed[o]} -lt ${count[o]} ]]; then
        allowed[o]=$((allowed[o] + 1))
        budget=$((budget - 1))
        progressed=1
      fi
    done
  done
  for t in "${!ANN_TEXT[@]}"; do
    o=${ANN_OWNER[t]}
    if [[ ${seen[o]} -lt ${allowed[o]} ]]; then
      annotation "${ANN_TEXT[t]}"
    else
      UNANNOTATED=$((UNANNOTATED + 1))
    fi
    seen[o]=$((seen[o] + 1))
  done
}

FAILED=0 PASSED=0 SKIPPED=0
MISSING=()
ROWS=() DETAILS=()
for i in "${!IDS[@]}"; do
  id=${IDS[$i]}
  if [[ ${#ONLY[@]} -gt 0 ]] && ! listed "$id" "${ONLY[@]}"; then continue; fi
  if [[ ${#SKIP[@]} -gt 0 ]] && listed "$id" "${SKIP[@]}"; then continue; fi
  rc=0
  out=$(cd "$ROOT" && "$BASH" "$CHECK_DIR/$id.sh" < <(emit_files "${SCOPES[$i]}")) || rc=$?
  case $rc in
    0)
      PASSED=$((PASSED + 1))
      printf 'PASS %s\n' "$id"
      ROWS+=("| $id | PASS | 0 |")
      ;;
    77)
      SKIPPED=$((SKIPPED + 1))
      printf 'SKIP %s (no files)\n' "$id"
      ROWS+=("| $id | SKIP (no files) | 0 |")
      ;;
    78)
      SKIPPED=$((SKIPPED + 1))
      MISSING+=("$id")
      printf 'SKIP %s (tool missing: %s)\n' "$id" "${TOOLS[$i]}"
      ROWS+=("| $id | SKIP (tool missing: ${TOOLS[$i]}) | 0 |")
      ;;
    *)
      FAILED=$((FAILED + 1))
      if [[ $rc -eq 1 ]]; then
        mapfile -t found < <(sanitize <<<"$out" | grep -v '^[[:space:]]*$' || true)
      else
        found=("check crashed (exit $rc)")
      fi
      if [[ ${#found[@]} -eq 0 ]]; then found=("check failed without findings"); fi
      total=${#found[@]}
      printf 'FAIL %s (%d)\n' "$id" "$total"
      ROWS+=("| $id | FAIL | $total |")
      shown=$total
      if [[ $VERBOSE -eq 0 && $total -gt $MAX_FINDINGS ]]; then shown=$MAX_FINDINGS; fi
      DETAILS+=("FAIL $id ($total)")
      for ((n = 0; n < shown; n++)); do
        printf '  %s\n' "${found[$n]}"
        DETAILS+=("    ${found[$n]}")
        if [[ $ANNOTATING -eq 1 ]]; then
          ANN_OWNER+=("$ANN_CHECKS")
          ANN_TEXT+=("${found[$n]}")
        fi
      done
      ANN_CHECKS=$((ANN_CHECKS + 1))
      if [[ $shown -lt $total ]]; then
        if [[ $ANNOTATING -eq 1 ]]; then UNANNOTATED=$((UNANNOTATED + total - shown)); fi
        printf '  ... %d more (use --verbose)\n' "$((total - shown))"
        DETAILS+=("    ... $((total - shown)) more (use --verbose)")
      fi
      ;;
  esac
done

if [[ $ANNOTATING -eq 1 && ${#ANN_TEXT[@]} -gt 0 ]]; then emit_annotations; fi
if [[ $UNANNOTATED -gt 0 ]]; then
  printf '::warning::quality-gate: %d findings have no annotation (see the log and the step summary)\n' "$UNANNOTATED"
fi

summary=$(printf 'quality-gate: %d failed, %d passed, %d skipped' "$FAILED" "$PASSED" "$SKIPPED")
printf '%s\n' "$summary"

if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
  {
    printf '### quality-gate\n\n%s\n\n| Check | Result | Findings |\n|---|---|---|\n' "$summary"
    printf '%s\n' "${ROWS[@]}"
    if [[ ${#DETAILS[@]} -gt 0 ]]; then
      printf '\n~~~~text\n'
      printf '%s\n' "${DETAILS[@]}"
      printf '~~~~\n'
    fi
  } >>"$GITHUB_STEP_SUMMARY"
fi

if [[ $FAILED -gt 0 ]]; then exit 1; fi
if [[ $STRICT -eq 1 && ${#MISSING[@]} -gt 0 ]]; then
  printf 'quality-gate: --strict: required tool missing for: %s\n' "${MISSING[*]}"
  exit 3
fi
exit 0
