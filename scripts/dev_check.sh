#!/usr/bin/env bash
# Minimal pytest set for touched paths: file-level reverse deps, not a domain
# directory. See TESTING.md.
#
#   scripts/dev_check.sh [--since <ref>] [path ...]
#
# Exit: 0 nothing to run or all passed (pytest 5 -> 0); 1 tests failed;
#       2 bad usage, trail missing, or a stale trail graph.
set -uo pipefail

# Same hermetic hook as `test_domains.sh`: tests point this at a throwaway repo.
REPO_ROOT="${HTF_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "$REPO_ROOT" || { echo "cannot enter repo root: $REPO_ROOT" >&2; exit 2; }

# PATH-shimmable so the harness needs no real graph; `--no-refresh` keeps it cheap.
TRAIL="${HTF_TRAIL_BIN:-trail}"
SINCE="origin/master"
PATHS=()

usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

while (($#)); do
  case "$1" in
    --since) shift; (($#)) || usage; SINCE="$1" ;;
    -h|--help) usage ;;
    -*) echo "unknown argument: $1" >&2; usage ;;
    *) PATHS+=("$1") ;;
  esac
  shift
done

# Merge-base diff plus untracked files, the `test_domains.sh:95-103` rule.
touched() {
  if ((${#PATHS[@]})); then printf '%s\n' "${PATHS[@]}"; return 0; fi
  local base
  base="$(git merge-base "$SINCE" HEAD 2>/dev/null)" || base=""
  [[ -n "$base" ]] || { echo "cannot resolve --since ref: $SINCE" >&2; return 2; }
  { git diff --name-only "$base"; git ls-files --others --exclude-standard; } | sort -u
}

# Public symbols of one file (leading `_` skipped), one per line.
skeleton_symbols() {
  "$TRAIL" skeleton "$1" --json --no-refresh 2>/dev/null | python3 -c '
import json, sys
try: doc = json.load(sys.stdin)
except Exception: sys.exit(3)
for entry in doc.get("entries", []):
    name = entry.get("name") or ""
    if name and not name.startswith("_"): print(name)
'
}

# `tests/` files calling one symbol; ambiguous names are scoped by defining path.
caller_tests() {
  "$TRAIL" callers "$2" --json --no-refresh 2>/dev/null | python3 -c '
import json, sys
path = sys.argv[1]
try: doc = json.load(sys.stdin)
except Exception: sys.exit(3)
matches = doc.get("matches", [])
scoped = [m for m in matches if (m.get("symbol") or {}).get("path") == path]
for match in scoped or matches:
    for hit in match.get("hits", []):
        p = hit.get("path") or ""
        if p.startswith("tests/") and p.endswith(".py"): print(p)
' "$1" | sort -u
}

# `backend/data/factors/tape.py` -> `backend.data.factors.tape`.
dotted_of() {
  local p="${1#./}"
  p="${p%.py}"
  p="${p%/__init__}"
  printf '%s' "${p//\//.}"
}

# Dotted-module import scan, the `test_domains.sh:190-213` rule: the module
# itself, plus `from <package> import ...` so a package-level user is not lost.
import_scan() {
  local dotted pkg
  dotted="$(dotted_of "$1")"
  pkg="${dotted%.*}"
  {
    grep -rlF --include='*.py' -- "$dotted" tests/ 2>/dev/null || true
    if [[ "$pkg" != "$dotted" ]]; then
      grep -rlE --include='*.py' -- \
        "^[[:space:]]*(from|import) ${pkg//./\\.}([[:space:]]|\$)" tests/ 2>/dev/null || true
    fi
  } | sort -u
}

FILES=()
_seen=" "
is_test_file() { local b="${1##*/}"; [[ "$b" == test_*.py || "$b" == *_test.py ]]; }
# Only real test files are collectable; a `conftest.py` would be a usage error.
add() {
  is_test_file "$1" || return 0
  case "$_seen" in
    *" $1 "*) return 0 ;;
  esac
  _seen="$_seen$1 "
  FILES+=("$1")
}

TOUCHED_OUT="$(touched)"
rc=$?
((rc == 0)) || exit 2
mapfile -t TOUCHED <<< "$TOUCHED_OUT"
DELEGATE=()

for p in ${TOUCHED[@]+"${TOUCHED[@]}"}; do
  [[ -n "$p" ]] || continue
  if [[ "$p" != *.py ]]; then
    DELEGATE+=("$p")
    continue
  fi
  # A touched test file is its own minimal set; reverse deps add nothing.
  if [[ "$p" == tests/* ]]; then
    if is_test_file "$p"; then add "$p"; else DELEGATE+=("$p"); fi
    continue
  fi
  symbols="$(skeleton_symbols "$p")"
  rc=$?
  if ((rc != 0)); then
    echo "trail unavailable or stale (exit $rc): $TRAIL skeleton $p" >&2
    exit 2
  fi
  for sym in $symbols; do
    hits="$(caller_tests "$p" "$sym")"
    rc=$?
    if ((rc != 0)); then
      echo "trail unavailable or stale (exit $rc): $TRAIL callers $sym" >&2
      exit 2
    fi
    for f in $hits; do add "$f"; done
  done
  for f in $(import_scan "$p"); do add "$f"; done
done

# Non-`.py` path, or an empty selection: let the domain runner decide. A
# `.py` path that selected nothing is handled the same way, never by passing a
# bare domain directory to pytest.
if ((${#FILES[@]} == 0)); then
  for p in ${TOUCHED[@]+"${TOUCHED[@]}"}; do
    [[ -n "$p" ]] || continue
    _dup=0
    for q in ${DELEGATE[@]+"${DELEGATE[@]}"}; do [[ "$q" == "$p" ]] && _dup=1; done
    ((_dup)) || DELEGATE+=("$p")
  done
fi

if ((${#DELEGATE[@]})); then
  for p in "${DELEGATE[@]}"; do
    echo "== dev_check: delegating $p to scripts/test_domains.sh"
    "$REPO_ROOT/scripts/test_domains.sh" --module "$p"
    rc=$?
    ((rc == 0)) || exit $rc
  done
fi

if ((${#FILES[@]} == 0)); then
  echo "== dev_check: nothing to run (no test file selected)"
  exit 0
fi

echo "== dev_check: ${#FILES[@]} test file(s)"
printf '  %s\n' "${FILES[@]}"
uv run pytest "${FILES[@]}" -x -q --lf
rc=$?
if ((rc == 5)); then
  echo "== dev_check: nothing to run (pytest collected no tests)"
  exit 0
fi
exit $rc
