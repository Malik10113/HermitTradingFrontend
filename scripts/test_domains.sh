#!/usr/bin/env bash
# Domain-scoped test runner. See TESTING.md.
#
#   scripts/test_domains.sh --changed [--since <ref>] [--fast]
#   scripts/test_domains.sh --module <path> [--fast]
#   scripts/test_domains.sh --domain engine [--jobs N|auto]
#   scripts/test_domains.sh --all [--jobs auto]
#
# Exit: 0 nothing to run, all passed, or only operator skips; 1 tests failed; 2 blocked or bad usage.
set -uo pipefail

# The checkout the runner maps and tests. `HTF_REPO_ROOT` is a test-only
# override (mirroring the `HTF_E2E_*` precedent) so the harness tests can drive
# a throwaway git repo; production runs use the script's own parent.
REPO_ROOT="${HTF_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "$REPO_ROOT" || { echo "cannot enter repo root: $REPO_ROOT" >&2; exit 2; }

ALL_DOMAINS=(data indicators engine api frontend e2e tooling)
FAST=0
MODE=""
SELECTED=()
# `--changed` compares against the merge-base of this ref and HEAD, so a commit
# on a topic branch still counts as "changed" until it is merged/pushed.
SINCE="origin/master"
MODULE_PATH=""
JOBS=""
PYTEST_XDIST_ARGS=()

usage() {
  sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'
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
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
  shift
done

[[ -n "$MODE" ]] || usage

if [[ -n "$JOBS" ]]; then
  if [[ "$JOBS" == "auto" ]]; then
    PYTEST_XDIST_ARGS=(-n auto)
  else
    PYTEST_XDIST_ARGS=(-n "$JOBS")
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
    data) [[ "$path" == backend/data/* || "$path" == scripts/build_bars.py || "$path" == scripts/build_catalog.py || "$path" == scripts/build_match_lifecycle.py || "$path" == scripts/build_trader_factors.py || "$path" == scripts/rolling_cohort_adaptive.py || "$path" == scripts/adaptive_q_fragility.py || "$path" == scripts/walkforward_consistency.py || "$path" == scripts/copy_trade_feasibility.py || "$path" == scripts/copy_trade_price_band.py || "$path" == scripts/copy_trade_sizing_sltp.py || "$path" == scripts/copy_trade_volatility_trend.py || "$path" == scripts/copy_trade_wallet_behavior_diagnostic.py || "$path" == scripts/copy_trade_entry_attribution.py || "$path" == scripts/copy_trade_wallet_inventory.py || "$path" == scripts/copy_trade_exit_policy.py || "$path" == scripts/copy_trade_entry_filters.py || "$path" == scripts/copy_trade_portfolio.py || "$path" == tests/data/test_adaptive_q_fragility.py || "$path" == tests/data/test_factors_consistency.py || "$path" == tests/data/test_copy_trade_feasibility.py || "$path" == tests/data/test_copy_trade_price_band.py || "$path" == tests/data/test_copy_trade_sizing_sltp.py || "$path" == tests/data/test_copy_trade_volatility.py || "$path" == tests/data/test_copy_trade_adaptive.py || "$path" == tests/data/test_copy_trade_wallet_behavior.py || "$path" == tests/data/test_copy_trade_model_window.py || "$path" == tests/data/test_copy_trade_wallet_behavior_diagnostic.py || "$path" == tests/data/test_copy_trade_volatility_trend.py || "$path" == tests/data/test_copy_trade_entry_attribution.py || "$path" == tests/data/test_copy_trade_inventory.py || "$path" == tests/data/test_copy_trade_inventory_contract.py || "$path" == tests/data/test_copy_trade_wallet_inventory.py || "$path" == tests/data/test_copy_trade_wallet_inventory_preregistration.py || "$path" == tests/data/test_copy_trade_exit_policy.py || "$path" == tests/data/test_copy_trade_entry_attribution_contract.py || "$path" == tests/data/test_copy_trade_attribution.py || "$path" == tests/data/test_copy_trade_wallet_history.py || "$path" == tests/data/test_copy_trade_entry_attribution_preregistration.py || "$path" == tests/data/test_walkforward_consistency.py || "$path" == tests/data/test_copy_trade_entry_filter_contract.py || "$path" == tests/data/test_copy_trade_entry_filters.py || "$path" == tests/data/test_copy_trade_entry_filters_runner.py || "$path" == tests/data/test_copy_trade_portfolio.py || "$path" == tests/data/test_copy_trade_portfolio_preregistration.py || "$path" == tests/data/test_copy_trade_portfolio_runner.py ]] ;;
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

# One pytest invocation for a domain directory. `--jobs` is appended last; when
# it was not requested no `-n` flag is passed at all (the pre-xdist behaviour).
pytest_domain() {
  local dir="$1"
  shift
  (uv run pytest "$dir" "$@" ${PYTEST_XDIST_ARGS[@]+"${PYTEST_XDIST_ARGS[@]}"}) || return 1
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
      # they gate the plan checker and the in-flight watchdog.
      local skill=".opencode/skills/parallel/scripts"
      if [[ -f "$skill/test_plan_check.mjs" ]]; then
        node "$skill/test_plan_check.mjs" || failed=1
      fi
      if [[ -f "$skill/test_watch_run.mjs" ]]; then
        node "$skill/test_watch_run.mjs" || failed=1
      fi
      if [[ -d "tests/tooling" ]] && find "tests/tooling" -name 'test_*.py' -o -name '*_test.py' | grep -q .; then
        if [[ $FAST -eq 1 ]]; then
          pytest_domain "tests/tooling" -q -x --no-header -m 'not slow' || failed=1
        else
          pytest_domain "tests/tooling" -q || failed=1
        fi
      fi
      ;;
    *)
      if [[ -d "tests/$domain" ]] && find "tests/$domain" -name 'test_*.py' -o -name '*_test.py' | grep -q .; then
        if [[ $FAST -eq 1 ]]; then
          pytest_domain "tests/$domain" -q -x --no-header -m 'not slow' || failed=1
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
    for f in ${CHANGED_PATHS[@]+"${CHANGED_PATHS[@]}"}; do
      [[ -n "$f" ]] || continue
      echo "  $f"
      printed=1
    done
    [[ $printed -eq 1 ]] || echo "  (none)"
    mapfile -t SELECTED < <(printf '%s\n' "${CHANGED_PATHS[@]}" | domains_for_files)
    echo "Domains for changed paths: ${SELECTED[*]:-none}"
    ;;
  module)
    MODULE_OUT="$(module_domains "$MODULE_PATH")"
    MODULE_RULE="${MODULE_OUT%%$'\n'*}"
    mapfile -t SELECTED < <(printf '%s\n' "$MODULE_OUT" | tail -n +2)
    echo "== module $MODULE_PATH (rule: $MODULE_RULE)"
    echo "Domains for module: ${SELECTED[*]:-none}"
    ;;
  all)
    SELECTED=("${ALL_DOMAINS[@]}")
    ;;
esac

[[ ${#SELECTED[@]} -gt 0 ]] || { echo "nothing to run: no domain selected (see the mapping above)"; exit 0; }

[[ -z "$JOBS" ]] || echo "== pytest parallelism: -n $JOBS"

STATUS=0
PASSED=()
BLOCKED=()
FAILED=()
SKIPPED=()
for d in "${SELECTED[@]}"; do
  run_domain "$d"
  result=$?
  case "$result" in
    0) PASSED+=("$d") ;;
    1) FAILED+=("$d"); STATUS=1 ;;
    2) BLOCKED+=("$d"); [[ $STATUS -eq 0 ]] && STATUS=2 ;;
    3) SKIPPED+=("$d") ;;
  esac
done
echo "== summary: passed=${PASSED[*]:-none}; blocked=${BLOCKED[*]:-none}; failed=${FAILED[*]:-none}; skipped=${SKIPPED[*]:-none}"
exit $STATUS
