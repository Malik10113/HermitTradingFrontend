# Testing

How the suite is organized, which tests a change must run, and how to run them.

> The runner has landed. Use `scripts/test_domains.sh` for domain-scoped runs;
> `--changed` prints the mapping it used. Missing prerequisites and domains
> without tests are reported as blocked, not passed. The `e2e` domain is
> operator-gated on `HTF_E2E`: unset, it is reported `skipped` (never a pass,
> and `--all` still exits 0); `HTF_E2E=1` runs the Playwright suite.

## The protocol, in one rule

> **A change runs the tests of the domain it touches, plus every domain that
> depends on it. Nothing else.** The full suite is a pre-push / pre-merge ritual,
> not a per-edit tax.

The suite is split into seven **domains**. One script is the only supported
entry point for domain-scoped runs; it encodes the mapping so nobody has to
remember it.

```bash
scripts/test_domains.sh --changed
scripts/test_domains.sh --changed --fast
scripts/test_domains.sh --domain engine
scripts/test_domains.sh --all
```

`--changed` prints the mapping it used, so a surprising selection is visible
before the tests start. Exit codes are 0 (selected checks passed, only operator
skips, or no changed paths), 1 (a test failed), and 2 (invalid usage or a
selected check is blocked). The final summary lists
`passed=...; blocked=...; failed=...; skipped=...`; a `skipped` domain is never
a pass.

## Domains

| Domain | Tests | Owns | Depends on |
|---|---|---|---|
| `frontend` | co-located `frontend/src/**/*.test.ts(x)` | `frontend/src` | — |
| `data` | `tests/data` | `backend/data`, `scripts/build_bars.py`, `scripts/build_catalog.py` | — |
| `indicators` | `tests/indicators` | `backend/indicators` | data |
| `engine` | `tests/engine` | `backend/engine` | data, indicators |
| `api` | `tests/api` | `backend/api`, `backend/main.py` | data, indicators, engine |
| `e2e` | `frontend/e2e` | `frontend/src`, `backend` | frontend, api |
| `tooling` | `tests/tooling` | `scripts` | — |

Rules for the runner:

- Map every changed path to the most specific owning glob.
- Add every transitive dependent domain.
- Unknown paths go to `tooling` and are printed, never dropped.
- A selected domain with no tests is blocked; it cannot count as a passing check.
- An operator skip (e2e without `HTF_E2E=1`) is reported `skipped`; it is
  neither a pass nor a failure and leaves the exit code at 0.

## Conventions

- Unit: Vitest for `frontend`; pytest for the Python domains.
- E2E: Playwright against a built app with real `var/` fixtures. The suite is
  `frontend/e2e/` (`testDir: "./e2e"` in `frontend/playwright.config.ts`);
  `tests/e2e/` is empty and is not the suite. The runner invokes it as
  `cd frontend && npx playwright test`. It drives the system Google Chrome
  (`channel: "chrome"`), so no browser download is needed at run time, but the
  runner's toolchain probe still expects `@playwright/test` and a Playwright
  browser cache. One-time setup, then build the frontend and start the app:

  ```bash
  cd frontend && npm i -D @playwright/test && npx playwright install --with-deps
  cd frontend && npm run build
  uv run uvicorn backend.main:app --host 127.0.0.1 --port 8788
  cd frontend && HTF_E2E=1 HTF_E2E_BASE_URL=http://127.0.0.1:8788 npx playwright test
  ```

  Run the whole domain through the runner with
  `HTF_E2E=1 scripts/test_domains.sh --domain e2e`. Without a reachable app the
  spec skips with a reason; it never silently passes. The runner reports e2e
  `skipped` when `HTF_E2E` is unset (a skip is never a pass; `--all` still exits
  0) and `blocked` when `HTF_E2E=1` but `@playwright/test` or the browser cache
  is missing.
- Golden fixtures: one indicator fixture per indicator, one deterministic
  backtest fixture with a known equity curve and trade count, and one fixture per
  execution profile (Frictionless = zero cost, Optimistic/Conservative/Stress =
  exact bps plus minimum absolute, Book = book walk, Book with stale/missing
  snapshot = Conservative fallback).
- Deterministic: seed anything random. A test that depends on wall-clock time
  is a bug.
- No network access. A test that needs the sibling data uses a checked-in
  fixture or skips with a reason.
- A test may not pass by mocking the thing under test.
- Missing data or a missing browser reports **skipped with a reason**, never a
  silent pass.
