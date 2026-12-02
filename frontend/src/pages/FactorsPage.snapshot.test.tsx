import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { FactorsPage } from "./FactorsPage";
import { resetSnapshotCache } from "../api/snapshot";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const walletOne = "0x1111111111111111111111111111111111111111";
const walletTwo = "0x2222222222222222222222222222222222222222";
const dataVersion = "dv-snap-01";
const asOf = "2026-05-31T23:59:59Z";

const traderOne = {
  rank: 1,
  wallet: walletOne,
  metric: "shrunk_roi",
  metric_value: 0.042,
  shrunk_roi: 0.042,
  raw_roi: 0.11,
  net_pnl_usd: 1830.5,
  shrunk_clv: 0.012,
  raw_clv: 0.019,
  resolved_markets_count: 64,
  total_fills_count: 410,
  total_notional_usd: 51200,
  win_rate: 0.58,
  maker_share: 0.31,
  predicted_alpha: 0.9,
  confidence_score: 0.77,
  composite_skill_score: 0.66,
  normalized_weight: 0.04,
  best_league: "epl",
  best_leg: "home",
  first_trade_ts_utc: "2025-08-01T10:00:00Z",
  last_trade_ts_utc: "2026-05-31T20:00:00Z",
};

const topTradersBody = {
  data_version: dataVersion,
  as_of_utc: asOf,
  metric: "shrunk_roi",
  top_k: 50,
  min_resolved_markets: 20,
  min_notional_usd: 1000,
  shrinkage_lambda: 30,
  league: null,
  available_snapshots: [asOf],
  factor_definitions: [],
  traders: [
    traderOne,
    { ...traderOne, rank: 2, wallet: walletTwo, best_league: "lal", best_leg: null },
  ],
};

const monthlyBody = {
  data_version: dataVersion,
  source: "stored",
  window_start_utc: "2025-08-01T10:00:00Z",
  window_end_utc: asOf,
  metric: "shrunk_roi",
  top_k: 50,
  min_resolved_markets: 20,
  min_notional_usd: 1000,
  shrinkage_lambda: 30,
  months: [
    {
      month: "2026-05",
      month_start_utc: "2026-05-01T00:00:00Z",
      month_end_utc: asOf,
      as_of_utc: asOf,
      window_start_utc: "2025-08-01T10:00:00Z",
      traders: [
        {
          rank: 1,
          wallet: walletOne,
          metric: "shrunk_roi",
          metric_value: 0.042,
          shrunk_roi: 0.042,
          raw_roi: 0.11,
          net_pnl_usd: 1830.5,
          shrunk_clv: 0.012,
          raw_clv: 0.019,
          resolved_markets_count: 64,
          total_fills_count: 410,
          total_notional_usd: 51200,
          all_notional_usd: 54000,
          win_rate: 0.58,
          maker_share: 0.31,
          last_trade_ts_utc: "2026-05-31T20:00:00Z",
        },
      ],
    },
  ],
};

const profileBody = {
  data_version: dataVersion,
  as_of_utc: asOf,
  wallet: walletOne,
  summary: traderOne,
  factor_breakdown: [],
  league_breakdown: [],
  recent_markets: [],
};

const modelBody = {
  data_version: dataVersion,
  estimator: "ridge",
  target: "composite",
  l2_alpha: 10,
  l1_ratio: 0,
  split_mode: "walk_forward",
  train_window: { start_utc: "2024-10-01T00:00:00Z", end_utc: asOf },
  holdout_window: { start_utc: "2026-01-01T00:00:00Z", end_utc: "2026-04-30T23:59:59Z" },
  right_censored_excluded_count: 0,
  train_metrics: { n_obs: 10, n_traders: 3, n_markets: 4 },
  holdout_metrics: { n_obs: 2, n_traders: 2, n_markets: 2 },
  coefficients: [],
  fixed_effects: {},
};

const consensusBody = {
  data_version: dataVersion,
  as_of_utc: asOf,
  league: null,
  markets: [],
};

const indexPath = "/dev-snapshot/index.json";

function stubRecording() {
  const calls: string[] = [];
  const files: Record<string, unknown> = {
    [indexPath]: {
      generated_at_utc: "2026-12-02T10:20:00Z",
      data_version: dataVersion,
      paths: {
        "/api/factors/top-traders": "top-traders.json",
        "/api/factors/top-traders/monthly": "top-traders-monthly.json",
        "/api/factors/model": "model.json",
        "/api/factors/consensus": "consensus.json",
        [`/api/factors/traders/${walletOne}`]: "trader.json",
      },
    },
    "/dev-snapshot/top-traders.json": topTradersBody,
    "/dev-snapshot/top-traders-monthly.json": monthlyBody,
    "/dev-snapshot/model.json": modelBody,
    "/dev-snapshot/consensus.json": consensusBody,
    "/dev-snapshot/trader.json": profileBody,
  };
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (!Object.hasOwn(files, url)) {
      throw new Error(`Unexpected request in snapshot page test: ${url}`);
    }
    return jsonResponse(files[url]);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/factors?snapshot=1"]}>
      <Routes>
        <Route path="/factors" element={<FactorsPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("FactorsPage in recorded-snapshot mode", () => {
  it("renders the recording, freezes the filters and never calls /api", async () => {
    resetSnapshotCache();
    window.history.replaceState({}, "", "/factors?snapshot=1");
    const { calls } = stubRecording();

    renderPage();

    // The leaderboard, the recorded data version and the badge all render.
    expect(
      await screen.findByRole("button", { name: `Inspect trader ${walletOne}` }),
    ).toBeInTheDocument();
    expect(screen.getByText(dataVersion)).toBeInTheDocument();
    expect(screen.getByTestId("snapshot-badge")).toHaveTextContent("Recorded snapshot");

    // The as-of, metric and league controls are visibly frozen.
    expect(screen.getByLabelText("As-of snapshot")).toBeDisabled();
    expect(screen.getByLabelText("Custom as-of snapshot")).toBeDisabled();
    expect(screen.getByLabelText("Filter by league")).toBeDisabled();
    const metricGroup = screen.getByRole("group", { name: "Ranking metric" });
    for (const button of within(metricGroup).getAllByRole("button")) {
      expect(button).toBeDisabled();
    }

    await waitFor(() => {
      expect(calls).toContain("/dev-snapshot/trader.json");
    });
    expect(calls.every((url) => url.startsWith("/dev-snapshot/"))).toBe(true);
    expect(calls.some((url) => url.startsWith("/api/"))).toBe(false);
  });

  it("shows the normal error state for an unrecorded trader profile", async () => {
    resetSnapshotCache();
    window.history.replaceState({}, "", "/factors?snapshot=1");
    const { calls } = stubRecording();

    renderPage();

    const second = await screen.findByRole("button", {
      name: `Inspect trader ${walletTwo}`,
    });
    await userEvent.click(second);

    // The wallet's profile was not recorded: the error names the missing path
    // instead of showing the first trader's data.
    expect(
      await screen.findByText(/snapshot missing for \/api\/factors\/traders\//),
    ).toBeInTheDocument();
    expect(calls).not.toContain(`/dev-snapshot/traders-${walletTwo}.json`);
    expect(calls.some((url) => url.startsWith("/api/"))).toBe(false);
  });
});
