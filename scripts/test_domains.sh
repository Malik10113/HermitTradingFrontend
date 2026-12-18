#!/usr/bin/env bash
# Domain-scoped test runner. See TESTING.md.
#
#   scripts/test_domains.sh --changed [--since <ref>] [--fast]
#   scripts/test_domains.sh --group <name> [--group <name> ...]
#   scripts/test_domains.sh --module <path> [--fast]
#   scripts/test_domains.sh --domain engine [--jobs N|auto]
#   scripts/test_domains.sh --all [--jobs auto]
#   scripts/test_domains.sh --slice <name> [--slice <name> ...] [--fast] [--jobs N|auto]
#   scripts/test_domains.sh --list-slices
#   any run: --with-stats  (include the `stats_mc` Monte Carlo tests, excluded from the default gate; --slice never excludes them)
#   any run: --diagnose  (after the run, ask an LLM about tests the watchdog interrupted; opt-in, sends code)
#
# Exit: 0 nothing to run, all passed, or only operator skips; 1 tests failed; 2 blocked or bad usage.
set -uo pipefail

# The checkout the runner maps and tests. `HTF_REPO_ROOT` is a test-only
# override (mirroring the `HTF_E2E_*` precedent) so the harness tests can drive
# a throwaway git repo; production runs use the script's own parent.
REPO_ROOT="${HTF_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO_ROOT" || { echo "cannot enter repo root: $REPO_ROOT" >&2; exit 2; }

ALL_DOMAINS=(data indicators engine api frontend e2e tooling)
FAST=0
WITH_STATS=0
# Set by --changed when a skill_bayes path changed and the stats_mc gate must run.
STATS_GATE_RUN=0
MODE=""
SELECTED=()
# `--changed` compares against the merge-base of this ref and HEAD, so a commit
# on a topic branch still counts as "changed" until it is merged/pushed.
SINCE="origin/master"
MODULE_PATH=""
GROUPS_FILE="${HTF_TEST_GROUPS:-tests/groups.json}"
GROUPS_SCRIPT="$SCRIPT_DIR/test_groups.py"
SELECTED_GROUPS=()
SLICES_FILE="${HTF_TEST_SLICES:-tests/slices.json}"
SLICES_SCRIPT="$SCRIPT_DIR/test_slices.py"
SELECTED_SLICES=()
DIAGNOSE=0
JOBS=""
PYTEST_XDIST_ARGS=()

usage() {
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
}

while (($#)); do
  case "$1" in
    --changed) MODE=changed ;;
    --all) MODE=all ;;
    --since)
      shift
      [[ $# -gt 0 ]] || usage
      SINCE="$1"
      ;;
    --module)
      MODE=module
      shift
      [[ $# -gt 0 ]] || usage
      MODULE_PATH="$1"
      ;;
    --slice)
      MODE=slice
      shift
      [[ $# -gt 0 ]] || usage
      SELECTED_SLICES+=("$1")
      ;;
    --diagnose) DIAGNOSE=1 ;;
    --list-slices)
      python3 "$SLICES_SCRIPT" --file "$SLICES_FILE" list
      exit $?
      ;;
    --group)
      MODE=group
      shift
      [[ $# -gt 0 ]] || usage
      SELECTED_GROUPS+=("$1")
      ;;
    --jobs)
      shift
      [[ $# -gt 0 ]] || usage
      case "$1" in
        auto) ;;
        *)
          if [[ ! "$1" =~ ^[1-9][0-9]*$ ]]; then
            echo "invalid --jobs: $1 (expected auto or a positive integer)" >&2
            usage
          fi
          ;;
      esac
      JOBS="$1"
      ;;
    --domain)
      MODE=domain
      shift
      [[ $# -gt 0 ]] || usage
      case "$1" in
        data|indicators|engine|api|frontend|e2e|tooling) ;;
        *) echo "unknown domain: $1" >&2; usage ;;
      esac
      SELECTED+=("$1")
      ;;
    --fast) FAST=1 ;;
    --with-stats) WITH_STATS=1 ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
  shift
done

[[ -n "$MODE" ]] || usage

# `--dist worksteal`: idle workers take queued tests from busy ones, so a few
# multi-minute statistical tests do not leave the other workers idle at the end.
if [[ -n "$JOBS" ]]; then
  if [[ "$JOBS" == "auto" ]]; then
    PYTEST_XDIST_ARGS=(-n auto --dist worksteal)
  else
    PYTEST_XDIST_ARGS=(-n "$JOBS" --dist worksteal)
  fi
fi

# Paths that differ from the merge-base of `SINCE` and HEAD, plus untracked
# files. The merge-base two-dot form (`git diff <base>`) is deliberate: the
# three-dot form (`<base>...HEAD`) compares committed trees only and would miss
# uncommitted edits. `git diff HEAD` would miss everything already committed on
# a topic branch, which was the false-green bug this replaces.
changed_files() {
  local base
  base="$(git merge-base "$SINCE" HEAD 2>/dev/null)"
  if [[ -z "$base" ]]; then
    echo "cannot resolve --since ref: $SINCE" >&2
    return 3
  fi
  { git diff --name-only "$base"; git ls-files --others --exclude-standard; } | sort -u
}

owns() {
  local domain="$1" path="$2"
  case "$domain" in
    data) [[ "$path" == backend/data/* || "$path" == scripts/build_bars.py || "$path" == scripts/build_catalog.py || "$path" == scripts/build_match_lifecycle.py || "$path" == scripts/build_trader_factors.py || "$path" == scripts/rolling_cohort_adaptive.py || "$path" == scripts/adaptive_q_fragility.py || "$path" == scripts/walkforward_consistency.py || "$path" == scripts/copy_trade_feasibility.py || "$path" == scripts/copy_trade_price_band.py || "$path" == scripts/copy_trade_sizing_sltp.py || "$path" == scripts/copy_trade_volatility_trend.py || "$path" == scripts/copy_trade_wallet_behavior_diagnostic.py || "$path" == scripts/copy_trade_entry_attribution.py || "$path" == scripts/copy_trade_wallet_inventory.py || "$path" == scripts/copy_trade_exit_policy.py || "$path" == scripts/copy_trade_entry_filters.py || "$path" == scripts/copy_trade_portfolio.py || "$path" == tests/data/test_adaptive_q_fragility.py || "$path" == tests/data/test_factors_consistency.py || "$path" == tests/data/test_copy_trade_feasibility.py || "$path" == tests/data/test_copy_trade_price_band.py || "$path" == tests/data/test_copy_trade_sizing_sltp.py || "$path" == tests/data/test_copy_trade_volatility.py || "$path" == tests/data/test_copy_trade_adaptive.py || "$path" == tests/data/test_copy_trade_wallet_behavior.py || "$path" == tests/data/test_copy_trade_model_window.py || "$path" == tests/data/test_copy_trade_wallet_behavior_diagnostic.py || "$path" == tests/data/test_copy_trade_volatility_trend.py || "$path" == tests/data/test_copy_trade_entry_attribution.py || "$path" == tests/data/test_copy_trade_inventory.py || "$path" == tests/data/test_copy_trade_inventory_contract.py || "$path" == tests/data/test_copy_trade_wallet_inventory.py || "$path" == tests/data/test_copy_trade_wallet_inventory_preregistration.py || "$path" == tests/data/test_copy_trade_exit_policy.py || "$path" == tests/data/test_copy_trade_entry_attribution_contract.py || "$path" == tests/data/test_copy_trade_attribution.py || "$path" == tests/data/test_copy_trade_wallet_history.py || "$path" == tests/data/test_copy_trade_entry_attribution_preregistration.py || "$path" == tests/data/test_walkforward_consistency.py || "$path" == tests/data/test_copy_trade_entry_filter_contract.py || "$path" == tests/data/test_copy_trade_entry_filters.py || "$path" == tests/data/test_copy_trade_entry_filters_runner.py || "$path" == tests/data/test_copy_trade_portfolio.py || "$path" == tests/data/test_copy_trade_portfolio_preregistration.py || "$path" == tests/data/test_copy_trade_portfolio_runner.py || "$path" == scripts/copy_trade_event_hedging.py || "$path" == tests/data/test_copy_trade_event_hedging.py || "$path" == tests/data/test_copy_trade_event_hedging_runner.py || "$path" == scripts/copy_trade_fee_rescore.py || "$path" == tests/data/test_copy_trade_fee_rescore.py ]] ;;
    indicators) [[ "$path" == backend/indicators/* ]] ;;
    engine) [[ "$path" == backend/engine/* || "$path" == backend/strategies/* || "$path" == backend/rules/* ]] ;;
    api) [[ "$path" == backend/api/* || "$path" == backend/jobs/* || "$path" == backend/main.py || "$path" == backend/config.py ]] ;;
    frontend) [[ "$path" == frontend/src/* || "$path" == frontend/package.json || "$path" == frontend/vite.config.* || "$path" == frontend/tsconfig*.json ]] ;;
    e2e) [[ "$path" == tests/e2e/* || "$path" == frontend/e2e/* || "$path" == frontend/playwright* ]] ;;
    tooling) [[ "$path" == scripts/* || "$path" == tests/tooling/* || "$path" == uv.lock || "$path" == pyproject.toml || "$path" == docs/* || "$path" == AGENTS.md || "$path" == TESTING.md ]] ;;
    *) return 1 ;;
  esac
}

dependents() {
  case "$1" in
    data) echo "indicators engine api e2e" ;;
    indicators) echo "engine api e2e" ;;
    engine) echo "api e2e" ;;
    api) echo "e2e" ;;
    frontend) echo "e2e" ;;
    e2e) echo "" ;;
    tooling) echo "" ;;
  esac
}

# Add every transitive dependent to a set of domains, de-duplicated and sorted.
with_dependents() {
  local out=() d dep
  for d in "$@"; do
    out+=("$d")
    for dep in $(dependents "$d"); do
      out+=("$dep")
    done
  done
  printf '%s\n' "${out[@]}" | awk 'NF' | sort -u
}

# Map a list of paths (stdin, one per line) to domains by owning glob, then add
# dependents. Unattributed paths are printed and routed to `tooling`, never
# dropped.
domains_for_files() {
  local list=() unknown=() f d matched
  while IFS= read -r f; do
    [[ -z "$f" ]] && continue
    matched=0
    for d in "${ALL_DOMAINS[@]}"; do
      if owns "$d" "$f"; then
        list+=("$d")
        matched=1
        break
      fi
    done
    [[ $matched -eq 0 ]] && unknown+=("$f")
  done
  if ((${#unknown[@]})); then
    echo "Unattributed paths (routed to tooling):" >&2
    printf '  %s\n' "${unknown[@]}" >&2
    list+=(tooling)
  fi
  ((${#list[@]})) || return 0
  with_dependents "${list[@]}"
}

map_changed() {
  local files rc
  files="$(changed_files)"
  rc=$?
  ((rc == 0)) || return "$rc"
  printf '%s\n' "$files" | domains_for_files
}

# `backend/data/factors/tape.py` -> `backend.data.factors.tape`; a package
# `__init__.py` maps to the package itself.
dotted_module() {
  local path="${1#./}"
  path="${path%.py}"
  path="${path%/__init__}"
  printf '%s' "${path//\//.}"
}

# Select the domains whose tests import a module, unioned with dependents. When
# no test imports it, fall back to the owning-glob mapping and say so. The first
# line of stdout is the rule that fired (`module-import` / `domain-fallback`);
# the remaining lines are the domains.
module_domains() {
  local path="$1" dotted hit domain d
  local hits=() list=()
  dotted="$(dotted_module "$path")"
  mapfile -t hits < <(grep -rlF --include='*.py' -- "$dotted" tests/ 2>/dev/null || true)
  for hit in "${hits[@]}"; do
    [[ -z "$hit" ]] && continue
    domain="${hit#tests/}"
    domain="${domain%%/*}"
    for d in "${ALL_DOMAINS[@]}"; do
      if [[ "$d" == "$domain" ]]; then
        list+=("$d")
        break
      fi
    done
  done
  if ((${#list[@]} == 0)); then
    echo "domain-fallback"
    printf '%s\n' "$path" | domains_for_files
    return 0
  fi
  echo "module-import"
  with_dependents "${list[@]}"
}

# --- pytest marker expression ----------------------------------------------
# `stats_mc` marks the planted-parameter Monte Carlo coverage tests. They leave
# the default gate (every mode except `--slice`, which keeps them); `--with-stats`
# keeps them everywhere. With `--fast` the `slow` exclusion joins the same
# expression, because pytest only honours the last `-m`. Sets MARK_ARGS.
MARK_ARGS=()
set_marker_args() {
  local kind="${1:-full}" expr=""
  MARK_ARGS=()
  if [[ $FAST -eq 1 ]]; then
    expr="not slow"
  fi
  if [[ "$kind" != "slice" && $WITH_STATS -eq 0 ]]; then
    expr="${expr:+$expr and }not stats_mc"
  fi
  if [[ -n "$expr" ]]; then
    MARK_ARGS=(-m "$expr")
  fi
  return 0
}

# --- feature test groups ---------------------------------------------------
# A group binds a feature's own files to the exact test files that cover it.
# `--group` runs those files; a group-aware `--changed`/`--module` prefers a
# group and falls back to the domain mapping for every ungrouped path.

group_tests() {
  python3 "$GROUPS_SCRIPT" --file "$GROUPS_FILE" tests "$1"
}

group_owner() {
  python3 "$GROUPS_SCRIPT" --file "$GROUPS_FILE" map "$1" | cut -f2-
}

# Return 0 when the group exists and its manifest entry is valid. The helper
# writes the reason (unknown group, missing test, bad manifest) to stderr.
group_is_valid() {
  group_tests "$1" >/dev/null
}

run_group() {
  local name="$1"
  local -a files=() args=(-q)
  local f failed=0
  mapfile -t files < <(group_tests "$name" 2>/dev/null)
  if ((${#files[@]} == 0)); then
    echo "   BLOCKED: group '$name' lists no tests"
    return 2
  fi
  for f in "${files[@]}"; do
    if [[ ! -f "$f" ]]; then
      echo "   BLOCKED: group '$name' lists missing test: $f"
      return 2
    fi
  done
  echo "== group: $name"
  if [[ $FAST -eq 1 ]]; then
    args+=(-x --no-header)
  fi
  set_marker_args full
  (uv run pytest "${files[@]}" "${args[@]}" ${MARK_ARGS[@]+"${MARK_ARGS[@]}"} ${PYTEST_XDIST_ARGS[@]+"${PYTEST_XDIST_ARGS[@]}"}) || failed=1
  return $failed
}

# --- test slices -------------------------------------------------------------
# A slice is a named part of a complete partition of every test file
# (tests/slices.json, resolved by scripts/test_slices.py). Slices run separately.

run_slice() {
  local name="$1"
  local -a files=() args=(-q)
  local failed=0
  if ! python3 "$SLICES_SCRIPT" --file "$SLICES_FILE" files "$name" >/dev/null; then
    echo "   BLOCKED: unknown slice '$name'"
    return 2
  fi
  mapfile -t files < <(python3 "$SLICES_SCRIPT" --file "$SLICES_FILE" files "$name")
  if ((${#files[@]} == 0)); then
    echo "   BLOCKED: slice '$name' has no test files"
    return 2
  fi
  echo "== slice: $name (${#files[@]} files)"
  if [[ $FAST -eq 1 ]]; then
    args+=(-x --no-header)
  fi
  set_marker_args slice
  (uv run pytest "${files[@]}" "${args[@]}" ${MARK_ARGS[@]+"${MARK_ARGS[@]}"} ${PYTEST_XDIST_ARGS[@]+"${PYTEST_XDIST_ARGS[@]}"}) || failed=1
  return $failed
}

# Roots the Playwright runner scans for specs. `frontend/e2e` is what the runner
# actually globs (`cd frontend && npx playwright test`, testDir "./e2e");
# `tests/e2e` is an extra root kept so a spec moved there is still detected.
# Overridable (test-only) so the harness tests can pin the empty case without
# mutating the checkout.
E2E_SPEC_DIRS="${HTF_E2E_SPEC_DIRS:-tests/e2e frontend/e2e}"

# Test-only overrides for the Playwright toolchain probe: the installed package
# and the browser cache. Production runs use the real paths, so a missing
# toolchain is reported as blocked instead of masquerading as a test failure.
E2E_PLAYWRIGHT_PKG="${HTF_E2E_PLAYWRIGHT_PKG:-frontend/node_modules/@playwright/test}"
E2E_BROWSERS_DIR="${HTF_E2E_BROWSERS_DIR:-${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}}"

e2e_has_specs() {
  local dir found
  for dir in $E2E_SPEC_DIRS; do
    [[ -d "$dir" ]] || continue
    found="$(find "$dir" -type f \( -name '*.spec.ts' -o -name '*.test.ts' \) -print -quit 2>/dev/null)"
    [[ -n "$found" ]] && return 0
  done
  return 1
}

e2e_toolchain_present() {
  [[ -e "$E2E_PLAYWRIGHT_PKG" ]] || return 1
  [[ -d "$E2E_BROWSERS_DIR" ]] || return 1
  return 0
}

# One pytest invocation for a domain directory. The marker expression comes
# before `--jobs`, which is appended last; when it was not requested no `-n`
# flag is passed at all (the pre-xdist behaviour).
pytest_domain() {
  local dir="$1"
  shift
  set_marker_args full
  (uv run pytest "$dir" "$@" ${MARK_ARGS[@]+"${MARK_ARGS[@]}"} ${PYTEST_XDIST_ARGS[@]+"${PYTEST_XDIST_ARGS[@]}"}) || return 1
  return 0
}

# True when `data` is among the selected domains. The data domain already ran
# the default-gate tests in these files, so the gate then only needs the
# Monte Carlo ones (`-m stats_mc`); otherwise the gate runs every test in them.
data_selected() {
  local d
  for d in ${SELECTED[@]+"${SELECTED[@]}"}; do
    [[ "$d" == data ]] && return 0
  done
  return 1
}

# The stats_mc gate for a changed skill_bayes module: its Monte Carlo tests run
# even though the default gate excludes them. Runs in the main checkout. Under
# `--fast` it is skipped (an operator skip, exit 3), not passed.
run_stats_gate() {
  local -a files=() marker=()
  local f
  if [[ $FAST -eq 1 ]]; then
    echo "== stats_mc gate: skipped under --fast (run --slice edge-stats or --with-stats)"
    return 3
  fi
  echo "== stats_mc gate"
  for f in tests/data/test_edge_skill_bayes*.py; do
    [[ -f "$f" ]] && files+=("$f")
  done
  if ((${#files[@]} == 0)); then
    echo "   BLOCKED: no tests/data/test_edge_skill_bayes*.py for the stats_mc gate"
    return 2
  fi
  if data_selected; then
    marker=(-m stats_mc)
    echo "   form: -m stats_mc (data domain selected; its default run covered the rest)"
  else
    echo "   form: no marker filter (data domain not selected; every test in the skill_bayes files runs)"
  fi
  (uv run pytest "${files[@]}" ${marker[@]+"${marker[@]}"} ${PYTEST_XDIST_ARGS[@]+"${PYTEST_XDIST_ARGS[@]}"}) || return 1
  return 0
}

run_domain() {
  local domain="$1"
  local failed=0
  local skipped=0
  echo "== domain: $domain"
  case "$domain" in
    frontend)
      if [[ -d frontend/node_modules ]]; then
        if [[ $FAST -eq 1 ]]; then
          (cd frontend && npm test -- --run --reporter=dot) || failed=1
        else
          (cd frontend && npm test -- --run) || failed=1
        fi
      else
        echo "   BLOCKED: frontend/node_modules absent (run npm install)"
        skipped=1
      fi
      ;;
    e2e)
      # `HTF_E2E` is the operator opt-in. Unset (or `0`) means the operator has
      # deliberately not run the suite: that is a skip (exit 0), never a pass
      # and never a shortfall. Once opted in, a missing toolchain is blocked
      # and a failing suite is failed.
      if [[ "${HTF_E2E:-0}" != "1" ]]; then
        echo "e2e: skipped (HTF_E2E not set; run with HTF_E2E=1 after installing @playwright/test)"
        return 3
      fi
      if ! e2e_has_specs; then
        echo "e2e: skipped (no Playwright specs found in: $E2E_SPEC_DIRS)"
        return 3
      fi
      if ! e2e_toolchain_present; then
        echo "   BLOCKED: @playwright/test or a Playwright browser is not installed (run npm install in frontend/)"
        skipped=1
      else
        (cd frontend && npx playwright test) || failed=1
      fi
      ;;
    tooling)
      # The vendored /parallel skill ships its own zero-dependency node tests;
      # they gate the plan checker, the watchdog and the review sharder.
      local skill=".opencode/skills/parallel/scripts"
      local test_file
      for test_file in "$skill"/test_*.mjs; do
        [[ -e "$test_file" ]] || continue
        node "$test_file" || failed=1
      done
      if [[ -d "tests/tooling" ]] && find "tests/tooling" -name 'test_*.py' -o -name '*_test.py' | grep -q .; then
        if [[ $FAST -eq 1 ]]; then
          pytest_domain "tests/tooling" -q -x --no-header || failed=1
        else
          pytest_domain "tests/tooling" -q || failed=1
        fi
      fi
      ;;
    *)
      if [[ -d "tests/$domain" ]] && find "tests/$domain" \( -name 'test_*.py' -o -name '*_test.py' \) -print -quit | grep -q .; then
        if [[ $FAST -eq 1 ]]; then
          pytest_domain "tests/$domain" -q -x --no-header || failed=1
        else
          pytest_domain "tests/$domain" -q || failed=1
        fi
      else
        echo "   BLOCKED: no tests found for domain '$domain'"
        skipped=1
      fi
      ;;
  esac
  if [[ $failed -ne 0 ]]; then
    return 1
  fi
  if [[ $skipped -ne 0 ]]; then
    return 2
  fi
  return 0
}

case "$MODE" in
  changed)
    CHANGED_OUT="$(changed_files)"
    CHANGED_RC=$?
    if ((CHANGED_RC != 0)); then
      exit 2
    fi
    mapfile -t CHANGED_PATHS <<< "$CHANGED_OUT"
    echo "== changed paths (--since $SINCE):"
    printed=0
    PATHS=()
    for f in ${CHANGED_PATHS[@]+"${CHANGED_PATHS[@]}"}; do
      [[ -n "$f" ]] || continue
      echo "  $f"
      PATHS+=("$f")
      printed=1
      # A skill_bayes change always runs its Monte Carlo tests, even though the
      # default gate excludes them; --with-stats already includes them.
      case "$f" in
        backend/data/copy_trade/edge/skill_bayes*.py|tests/data/test_edge_skill_bayes*.py)
          [[ $WITH_STATS -eq 1 ]] || STATS_GATE_RUN=1
          ;;
      esac
    done
    [[ $printed -eq 1 ]] || echo "  (none)"

    UNGROUPED=()
    if ((${#PATHS[@]})) && [[ -f "$GROUPS_FILE" ]]; then
      GROUP_MAP="$(python3 "$GROUPS_SCRIPT" --file "$GROUPS_FILE" map "${PATHS[@]}")" || {
        echo "invalid test-group manifest: $GROUPS_FILE" >&2
        exit 2
      }
      declare -A SEEN_GROUPS=()
      while IFS=$'\t' read -r path group; do
        [[ -n "$path" ]] || continue
        if [[ "$group" == "-" ]]; then
          UNGROUPED+=("$path")
        elif [[ -z "${SEEN_GROUPS[$group]+x}" ]]; then
          SEEN_GROUPS[$group]=1
          SELECTED_GROUPS+=("$group")
        fi
      done <<< "$GROUP_MAP"
    else
      UNGROUPED=(${PATHS[@]+"${PATHS[@]}"})
    fi

    if ((${#UNGROUPED[@]})); then
      mapfile -t SELECTED < <(printf '%s\n' "${UNGROUPED[@]}" | domains_for_files)
    else
      SELECTED=()
    fi
    echo "Groups for changed paths: ${SELECTED_GROUPS[*]:-none}"
    echo "Domains for changed paths: ${SELECTED[*]:-none}"
    ;;
  module)
    SELECTED=()
    if [[ -f "$GROUPS_FILE" ]]; then
      GROUP_LINE="$(group_owner "$MODULE_PATH")" || {
        echo "invalid test-group manifest: $GROUPS_FILE" >&2
        exit 2
      }
    else
      GROUP_LINE="-"
    fi
    if [[ -n "$GROUP_LINE" && "$GROUP_LINE" != "-" ]]; then
      SELECTED_GROUPS=("$GROUP_LINE")
      echo "== module $MODULE_PATH (rule: group)"
      echo "Groups for module: $GROUP_LINE"
    else
      MODULE_OUT="$(module_domains "$MODULE_PATH")"
      MODULE_RULE="${MODULE_OUT%%$'\n'*}"
      mapfile -t SELECTED < <(printf '%s\n' "$MODULE_OUT" | tail -n +2)
      echo "== module $MODULE_PATH (rule: $MODULE_RULE)"
      echo "Domains for module: ${SELECTED[*]:-none}"
    fi
    ;;
  group)
    SELECTED=()
    if [[ ! -f "$GROUPS_FILE" ]]; then
      echo "BLOCKED: test-group manifest absent: $GROUPS_FILE" >&2
      exit 2
    fi
    declare -A SEEN_GROUPS=()
    DEDUPED_GROUPS=()
    for g in "${SELECTED_GROUPS[@]}"; do
      if ! group_is_valid "$g"; then
        exit 2
      fi
      if [[ -z "${SEEN_GROUPS[$g]+x}" ]]; then
        SEEN_GROUPS[$g]=1
        DEDUPED_GROUPS+=("$g")
      fi
    done
    SELECTED_GROUPS=("${DEDUPED_GROUPS[@]}")
    echo "Groups: ${SELECTED_GROUPS[*]}"
    ;;
  all)
    SELECTED_GROUPS=()
    SELECTED=("${ALL_DOMAINS[@]}")
    ;;
  slice)
    echo "Slices: ${SELECTED_SLICES[*]}"
    ;;
esac

if ((${#SELECTED_GROUPS[@]})); then
  for g in "${SELECTED_GROUPS[@]}"; do
    group_is_valid "$g" || exit 2
  done
fi

if ((${#SELECTED[@]} == 0 && ${#SELECTED_GROUPS[@]} == 0 && ${#SELECTED_SLICES[@]} == 0 && STATS_GATE_RUN == 0)); then
  echo "nothing to run: no domain or group selected (see the mapping above)"
  exit 0
fi

[[ -z "$JOBS" ]] || echo "== pytest parallelism: -n $JOBS"

# Watchdog (tests/_watchdog.py): one run id per invocation, so interrupted-test bundles land together.
export HTF_TEST_RUN_ID="${HTF_TEST_RUN_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
WATCHDOG_RUN_DIR="${HTF_TEST_WATCHDOG_DIR:-$REPO_ROOT/var/test_watchdog}/$HTF_TEST_RUN_ID"

STATUS=0
PASSED=()
BLOCKED=()
FAILED=()
SKIPPED=()
for sl in ${SELECTED_SLICES[@]+"${SELECTED_SLICES[@]}"}; do
  run_slice "$sl"
  result=$?
  case "$result" in
    0) PASSED+=("slice:$sl") ;;
    1) FAILED+=("slice:$sl"); STATUS=1 ;;
    2) BLOCKED+=("slice:$sl"); [[ $STATUS -eq 0 ]] && STATUS=2 ;;
  esac
done
for g in "${SELECTED_GROUPS[@]}"; do
  run_group "$g"
  result=$?
  case "$result" in
    0) PASSED+=("group:$g") ;;
    1) FAILED+=("group:$g"); STATUS=1 ;;
    2) BLOCKED+=("group:$g"); [[ $STATUS -eq 0 ]] && STATUS=2 ;;
  esac
done
for d in "${SELECTED[@]}"; do
  domain_start="$(date +%s)"
  run_domain "$d"
  result=$?
  echo "== domain: $d took $(( $(date +%s) - domain_start ))s"
  case "$result" in
    0) PASSED+=("$d") ;;
    1) FAILED+=("$d"); STATUS=1 ;;
    2) BLOCKED+=("$d"); [[ $STATUS -eq 0 ]] && STATUS=2 ;;
    3) SKIPPED+=("$d") ;;
  esac
done
if [[ $STATS_GATE_RUN -eq 1 ]]; then
  gate_start="$(date +%s)"
  run_stats_gate
  result=$?
  echo "== stats_mc gate took $(( $(date +%s) - gate_start ))s"
  case "$result" in
    0) PASSED+=("stats_mc") ;;
    1) FAILED+=("stats_mc"); STATUS=1 ;;
    2) BLOCKED+=("stats_mc"); [[ $STATUS -eq 0 ]] && STATUS=2 ;;
    3) SKIPPED+=("stats_mc") ;;
  esac
fi
if compgen -G "$WATCHDOG_RUN_DIR/*.json" >/dev/null; then
  n_wd=$(find "$WATCHDOG_RUN_DIR" -maxdepth 1 -name '*.json' | wc -l)
  echo "== watchdog: $n_wd test(s) ran past their budget; bundles in $WATCHDOG_RUN_DIR"
  if [[ $DIAGNOSE -eq 1 ]]; then
    python3 "$SCRIPT_DIR/diagnose_test_timeouts.py" "$WATCHDOG_RUN_DIR" || echo "== watchdog: diagnosis incomplete (see above)"
  else
    echo "   diagnose with: python3 scripts/diagnose_test_timeouts.py $WATCHDOG_RUN_DIR   (or rerun with --diagnose)"
  fi
fi
echo "== summary: passed=${PASSED[*]:-none}; blocked=${BLOCKED[*]:-none}; failed=${FAILED[*]:-none}; skipped=${SKIPPED[*]:-none}"
exit $STATUS
