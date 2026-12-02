#!/usr/bin/env bash
# Build structurally faithful development artifacts under var/dev and, with
# --record, capture the dashboard's read paths into a replayable snapshot.
#
#   scripts/build_dev_artifacts.sh --sample-from YYYY-MM-DD --sample-to YYYY-MM-DD \
#       [--max-wallets N] [--record]
#   scripts/build_dev_artifacts.sh --check
#
# The build writes only under var/dev (HTF_VAR=var/dev); the sibling data tree
# and the canonical var/ are read-only. --check verifies the artifacts already
# produced, without rebuilding. Run --record to build, record and verify.
#
# Exit: 0 success; 1 build, record or check failed; 2 bad usage or HTF_VAR guard.
set -euo pipefail

cd "$(dirname "$0")/.."

SAMPLE_FROM=""
SAMPLE_TO=""
MAX_WALLETS=""
RECORD=0
CHECK=0
WORK_TMP=""
SERVER_PID=""

usage() {
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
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
# it must never point at the canonical var/. Only var/dev* is accepted.
if [[ -n "${HTF_VAR:-}" ]]; then
  case "${HTF_VAR%/}" in
    var/dev|var/dev/*) ;;
    *)
      echo "refusing HTF_VAR=${HTF_VAR}: development artifacts are written under var/dev" >&2
      echo "unset HTF_VAR or set it to HTF_VAR=var/dev" >&2
      exit 2
      ;;
  esac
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
  WORK_TMP="$(mktemp -d "${TMPDIR:-/tmp}/htf-snapshot.XXXXXX")"
  local out="$WORK_TMP/snapshot"

  curl -fsS "http://127.0.0.1:8799/api/meta" -o "$WORK_TMP/meta.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/top-traders" -o "$WORK_TMP/top-traders.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/top-traders/monthly" \
    -o "$WORK_TMP/top-traders-monthly.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/model" -o "$WORK_TMP/model.json"
  curl -fsS "http://127.0.0.1:8799/api/factors/consensus" -o "$WORK_TMP/consensus.json"

  local wallet
  wallet="$(uv run python - "$WORK_TMP/top-traders.json" <<'PY'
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
  curl -fsS "http://127.0.0.1:8799/api/factors/traders/${wallet}" -o "$WORK_TMP/trader.json"

  mkdir -p "$out"
  for file in meta top-traders top-traders-monthly model consensus trader; do
    mv "$WORK_TMP/${file}.json" "$out/${file}.json"
  done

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
  local meta_body="$WORK_TMP/meta.json"
  local traders_body="$WORK_TMP/check-top-traders.json"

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
  WORK_TMP="${WORK_TMP:-$(mktemp -d "${TMPDIR:-/tmp}/htf-snapshot.XXXXXX")}"
  start_server || exit 1
fi

if ((RECORD == 1)); then
  echo "== recording dashboard snapshot from http://127.0.0.1:8799" >&2
  record_snapshot
fi

if ((CHECK == 1)); then
  echo "== checking http://127.0.0.1:8799 against var/dev" >&2
  check_server || exit 1
fi

stop_server
echo "ok" >&2
