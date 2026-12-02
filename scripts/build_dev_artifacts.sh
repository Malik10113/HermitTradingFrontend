#!/usr/bin/env bash
# Build structurally faithful development artifacts under var/dev and, with
# --record, capture the dashboard's read paths into a replayable snapshot.
#
#   scripts/build_dev_artifacts.sh --sample-from YYYY-MM-DD --sample-to YYYY-MM-DD \
#       [--max-wallets N] [--record]
#   scripts/build_dev_artifacts.sh --check
#
# The build writes only under var/dev: HTF_VAR must be unset (or empty) or
# exactly var/dev. The sibling data tree and the canonical var/ are read-only.
# --check verifies the artifacts already produced -- the factor cache and the
# whole var/dev/snapshots tree -- without rebuilding. Run --record to build,
# record and verify.
#
# Exit: 0 success; 1 build, record or check failed; 2 bad usage or HTF_VAR guard.
set -euo pipefail

REPO_ROOT="${HTF_REPO_ROOT:-$(dirname "$0")/..}"
[[ -d "$REPO_ROOT" ]] || {
  echo "no repository root at ${REPO_ROOT} (HTF_REPO_ROOT)" >&2
  exit 2
}
cd "$REPO_ROOT"

SAMPLE_FROM=""
SAMPLE_TO=""
MAX_WALLETS=""
RECORD=0
CHECK=0
WORK_TMP=""
SERVER_PID=""

usage() {
  awk 'NR > 1 { if (!/^#/) exit; sub(/^# ?/, ""); print }' "$0"
}

die_usage() {
  echo "$*" >&2
  echo >&2
  usage >&2
  exit 2
}

cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM -- "-$SERVER_PID" 2>/dev/null || kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  if [[ -n "$WORK_TMP" && -d "$WORK_TMP" ]]; then
    rm -rf "$WORK_TMP"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

while (($#)); do
  case "$1" in
    --sample-from)
      shift
      (($#)) || die_usage "--sample-from needs YYYY-MM-DD"
      SAMPLE_FROM="$1"
      ;;
    --sample-to)
      shift
      (($#)) || die_usage "--sample-to needs YYYY-MM-DD"
      SAMPLE_TO="$1"
      ;;
    --max-wallets)
      shift
      (($#)) || die_usage "--max-wallets needs a positive integer"
      MAX_WALLETS="$1"
      ;;
    --record) RECORD=1 ;;
    --check) CHECK=1 ;;
    -h|--help)
      usage
      exit 0
      ;;
    *) die_usage "unknown argument: $1" ;;
  esac
  shift
done

# `--check` alone verifies what is already under var/dev; any build (the
# default, or --record) needs an explicit window. There is no default range.
BUILD=1
if ((CHECK == 1 && RECORD == 0)) && [[ -z "$SAMPLE_FROM" && -z "$SAMPLE_TO" ]]; then
  BUILD=0
fi

if ((BUILD == 1)); then
  [[ -n "$SAMPLE_FROM" ]] || die_usage "--sample-from YYYY-MM-DD is required"
  [[ -n "$SAMPLE_TO" ]] || die_usage "--sample-to YYYY-MM-DD is required"
fi

for value in "$SAMPLE_FROM" "$SAMPLE_TO"; do
  [[ -z "$value" ]] && continue
  [[ "$value" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
    || die_usage "expected YYYY-MM-DD, got: $value"
done
# The builders accept only timezone-aware UTC; a bare date means midnight UTC.
[[ -n "$SAMPLE_FROM" ]] && SAMPLE_FROM="${SAMPLE_FROM}T00:00:00Z"
[[ -n "$SAMPLE_TO" ]] && SAMPLE_TO="${SAMPLE_TO}T00:00:00Z"

if [[ -n "$MAX_WALLETS" ]]; then
  [[ "$MAX_WALLETS" =~ ^[1-9][0-9]*$ ]] \
    || die_usage "--max-wallets needs a positive integer, got: $MAX_WALLETS"
fi

# Mirror the builder guard: a sample build rewrites the shared factor cache, so
# it must never point at the canonical var/. Only exactly var/dev is accepted;
# an unset or empty HTF_VAR is fine because the script exports var/dev below.
if [[ -n "${HTF_VAR:-}" && "${HTF_VAR%/}" != "var/dev" ]]; then
  echo "refusing HTF_VAR=${HTF_VAR}: development artifacts are written under var/dev" >&2
  echo "unset HTF_VAR or set it to exactly HTF_VAR=var/dev" >&2
  exit 2
fi
export HTF_VAR=var/dev
export HTF_PORT=8799

mkdir -p var/dev
# The builders read the read-only lifecycle/settlement/instruments/raw inputs
# from the canonical var/. Seed the dev var from it once; never write back.
for name in lifecycle settlement instruments raw; do
  if [[ ! -e "var/dev/${name}" && -e "var/${name}" ]]; then
    echo "seeding var/dev/${name} from var/${name}" >&2
    cp -a "var/${name}" "var/dev/${name}"
  fi
done

start_server() {
  if curl -fsS "http://127.0.0.1:8799/api/health" >/dev/null 2>&1; then
    echo "port 8799 is already serving; refusing to reuse an unknown server" >&2
    return 1
  fi
  # A dedicated session keeps the server's whole process group killable, so a
  # failed record cannot leave an orphan listening on 8799.
  setsid --wait uv run uvicorn backend.main:app --host 127.0.0.1 --port 8799 &
  SERVER_PID=$!
  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:8799/api/health" >/dev/null 2>&1; then
      return 0
    fi
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "server exited before answering /api/health" >&2
      SERVER_PID=""
      return 1
    fi
    sleep 0.5
  done
  echo "server did not answer /api/health on 127.0.0.1:8799 within 30 s" >&2
  return 1
}

stop_server() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM -- "-$SERVER_PID" 2>/dev/null || kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  SERVER_PID=""
}

record_snapshot() {
  local snapshots="var/dev/snapshots"
  # One temp dir per run, created by the caller and removed by the EXIT trap.
  local out="$WORK_TMP/record"
  mkdir -p "$out"

  curl -fsS "http://127.0.0.1:8799/api/meta" -o "$out/meta.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/top-traders" -o "$out/top-traders.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/top-traders/monthly" \
    -o "$out/top-traders-monthly.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/model" -o "$out/model.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/consensus" -o "$out/consensus.json"

  local wallet
  wallet="$(uv run python - "$out/top-traders.json" <<'PY'
import json
import sys

body = json.load(open(sys.argv[1], encoding="utf-8"))
traders = body.get("traders") or []
if not traders:
    raise SystemExit("the top-traders response has no traders to record a profile for")
wallet = traders[0].get("wallet")
if not wallet:
    raise SystemExit("the first top trader has no wallet to record a profile for")
print(wallet)
PY
)"
  curl -fsS "http://127.0.0.1:8799/api/factors/traders/${wallet}" -o "$out/trader.json"

  uv run python - "$out" "$wallet" <<'PY'
import datetime
import json
import pathlib
import sys

out = pathlib.Path(sys.argv[1])
wallet = sys.argv[2]
meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
traders = json.loads((out / "top-traders.json").read_text(encoding="utf-8"))

data_version = meta.get("data_version") or traders.get("data_version") or "unavailable"
paths = {
    "/api/meta": "meta.json",
    "/api/factors/top-traders": "top-traders.json",
    "/api/factors/top-traders/monthly": "top-traders-monthly.json",
    "/api/factors/model": "model.json",
    "/api/factors/consensus": "consensus.json",
    f"/api/factors/traders/{wallet}": "trader.json",
}
index = {
    "generated_at_utc": datetime.datetime.now(datetime.timezone.utc)
    .replace(microsecond=0)
    .isoformat()
    .replace("+00:00", "Z"),
    "data_version": data_version,
    "paths": paths,
}
(out / "index.json").write_text(
    json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
print(f"index: {len(paths)} paths, data_version={data_version}", file=sys.stderr)
PY

  rm -rf "$snapshots"
  mv "$out" "$snapshots"
  echo "recorded $(find "$snapshots" -maxdepth 1 -name '*.json' | wc -l) files under ${snapshots}/" >&2
}

check_server() {
  local check_dir="$WORK_TMP/check"
  local meta_body="$check_dir/meta.json"
  local traders_body="$check_dir/top-traders.json"
  mkdir -p "$check_dir"

  if ! curl -fsS "http://127.0.0.1:8799/api/meta" -o "$meta_body"; then
    echo "check failed: /api/meta is not 200" >&2
    return 1
  fi
  if ! curl -fsS "http://127.0.0.1:8799/api/factors/top-traders" -o "$traders_body"; then
    echo "check failed: /api/factors/top-traders is not 200" >&2
    return 1
  fi
  uv run python - "$meta_body" "$traders_body" <<'PY'
import json
import sys

meta = json.load(open(sys.argv[1], encoding="utf-8"))
body = json.load(open(sys.argv[2], encoding="utf-8"))
traders = body.get("traders") or []
print(
    f"check: meta data_version={meta.get('data_version')!r} "
    f"traders={len(traders)} data_version={body.get('data_version')!r}",
    file=sys.stderr,
)
if not traders:
    raise SystemExit("check failed: the top-traders response has no traders")
PY
}

verify_snapshots() {
  # Validate the recording the dashboard replays: index.json must map at least
  # six /api/... paths and every mapped file must exist and hold a non-empty
  # JSON object or array. This runs before the server is started, so a bad
  # snapshot tree fails without touching the backend. It uses the system
  # interpreter on purpose: the preflight must not assume a resolved project
  # environment (the tooling tests point HTF_REPO_ROOT at a bare tmp tree).
  local py
  py="$(command -v python3 || command -v python)" || {
    echo "check failed: python3 is required to verify var/dev/snapshots" >&2
    return 1
  }
  "$py" - "var/dev/snapshots" <<'PY'
import json
import pathlib
import sys


def fail(message: str) -> None:
    raise SystemExit(f"check failed: {message}")


root = pathlib.Path(sys.argv[1])
index_path = root / "index.json"
if not index_path.is_file():
    fail(
        f"no snapshot index at {index_path}; "
        "record one with scripts/build_dev_artifacts.sh --record"
    )
try:
    index = json.loads(index_path.read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    fail(f"{index_path} is not readable JSON: {exc}")
if not isinstance(index, dict):
    fail(f"{index_path} is not a JSON object")
paths = index.get("paths")
if not isinstance(paths, dict) or not paths:
    fail(f"{index_path} has no paths mapping")
api_paths = {
    str(key): value
    for key, value in paths.items()
    if isinstance(key, str) and key.startswith("/api/")
}
if len(api_paths) < 6:
    fail(
        f"{index_path} maps {len(api_paths)} /api/... paths, need at least 6; "
        "record one with scripts/build_dev_artifacts.sh --record"
    )
for key in sorted(api_paths):
    name = api_paths[key]
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
    ):
        fail(f"{index_path} maps {key} to an unusable file name: {name!r}")
    target = root / name
    if not target.is_file():
        fail(f"snapshot file {target} for {key} is missing")
    try:
        body = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"snapshot file {target} for {key} is not readable JSON: {exc}")
    if not isinstance(body, (dict, list)) or not body:
        fail(f"snapshot file {target} for {key} is an empty JSON object/array")
print(f"check: {len(api_paths)} recorded /api paths under {root}", file=sys.stderr)
PY
}

if ((BUILD == 1)); then
  echo "== building sample factor artifacts under var/dev (${SAMPLE_FROM} .. ${SAMPLE_TO})" >&2
  uv run python scripts/build_trader_factors.py \
    --sample-from "$SAMPLE_FROM" \
    --sample-to "$SAMPLE_TO" \
    ${MAX_WALLETS:+--max-wallets "$MAX_WALLETS"} \
    --timings
  echo "== building monthly leaderboards under var/dev" >&2
  uv run python scripts/build_trader_leaderboards.py
fi

if ((CHECK == 1 || RECORD == 1)); then
  if [[ ! -f "var/dev/factors/trader_tape_events.parquet" ]]; then
    echo "no dev factor cache under var/dev/factors; run the build (with --record) first" >&2
    exit 1
  fi
  if ((CHECK == 1 && RECORD == 0)); then
    # A bad snapshot tree must fail before the backend is started.
    verify_snapshots || exit 1
    if [[ -n "${HTF_DEV_CHECK_PREFLIGHT_ONLY:-}" ]]; then
      echo "check: snapshot preflight only; the server was not started" >&2
      exit 0
    fi
  fi
  # One temp dir for the whole run; the EXIT trap removes it on every path.
  WORK_TMP="$(mktemp -d "${TMPDIR:-/tmp}/htf-snapshot.XXXXXX")"
  start_server || exit 1
fi

if ((RECORD == 1)); then
  echo "== recording dashboard snapshot from http://127.0.0.1:8799" >&2
  record_snapshot
fi

if ((CHECK == 1)); then
  if ((RECORD == 1)); then
    echo "== checking the snapshot tree just recorded under var/dev/snapshots" >&2
    verify_snapshots || exit 1
  fi
  echo "== checking http://127.0.0.1:8799 against var/dev" >&2
  check_server || exit 1
fi

stop_server
echo "ok" >&2
