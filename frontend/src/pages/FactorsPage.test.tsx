import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { FactorsPage } from "./FactorsPage";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const walletOne = "0x1111111111111111111111111111111111111111";
const walletTwo = "0x2222222222222222222222222222222222222222";
const instrumentId = "epl-bou-ars-2026-05-01-bou-YES.POLYMARKET";
const dataVersion = "dv-factors-20260531";

const factorDefinitions = [
  {
    id: "net_clv",
    label: "Net CLV",
    group: "skill",
    unit: "pts",
    higher_is_better: true,
    description: "Direction-signed entry-to-closing-price difference.",
  },
  {
    id: "max_drawdown",
    label: "Max drawdown",
    group: "risk",
    unit: "ratio",
    higher_is_better: false,
    description: "Deepest peak-to-trough equity decline.",
  },
];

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

// Every optional skill metric is null: the page must print "not available",
// never 0 and never a guessed value.
const traderTwo = {
  rank: 2,
  wallet: walletTwo,
  metric: "shrunk_roi",
  metric_value: null,
  shrunk_roi: null,
  raw_roi: null,
  net_pnl_usd: null,
  shrunk_clv: null,
  raw_clv: null,
  resolved_markets_count: 38,
  total_fills_count: 151,
  total_notional_usd: 22150,
  win_rate: null,
  maker_share: null,
  predicted_alpha: null,
  confidence_score: null,
  composite_skill_score: null,
  normalized_weight: null,
  best_league: "lal",
  best_leg: null,
  first_trade_ts_utc: null,
  last_trade_ts_utc: null,
};

const topTradersBody = {
  data_version: dataVersion,
  as_of_utc: "2026-05-31T23:59:59Z",
  metric: "shrunk_roi",
  top_k: 50,
  min_resolved_markets: 20,
  min_notional_usd: 1000,
  shrinkage_lambda: 30,
  league: null,
  available_snapshots: ["2026-04-30T23:59:59Z", "2026-05-31T23:59:59Z"],
  factor_definitions: factorDefinitions,
  traders: [traderOne, traderTwo],
};

const monthlyTradersBody = {
  data_version: dataVersion,
  source: "stored",
  window_start_utc: "2025-08-01T10:00:00Z",
  window_end_utc: "2026-05-31T23:59:59Z",
  metric: "shrunk_roi",
  top_k: 50,
  min_resolved_markets: 20,
  min_notional_usd: 1000,
  shrinkage_lambda: 30,
  months: [
    {
      month: "2026-04",
      month_start_utc: "2026-04-01T00:00:00Z",
      month_end_utc: "2026-04-30T23:59:59Z",
      as_of_utc: "2026-04-30T23:59:59Z",
      window_start_utc: "2025-08-01T10:00:00Z",
      traders: [],
    },
    {
      month: "2026-05",
      month_start_utc: "2026-05-01T00:00:00Z",
      month_end_utc: "2026-05-31T23:59:59Z",
      as_of_utc: "2026-05-31T23:59:59Z",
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
        {
          rank: 2,
          wallet: walletTwo,
          metric: "shrunk_roi",
          metric_value: null,
          shrunk_roi: null,
          raw_roi: null,
          net_pnl_usd: null,
          shrunk_clv: null,
          raw_clv: null,
          resolved_markets_count: 38,
          total_fills_count: 151,
          total_notional_usd: 22150,
          all_notional_usd: 22150,
          win_rate: null,
          maker_share: null,
          last_trade_ts_utc: null,
        },
      ],
    },
  ],
};

function profileBody(wallet: string) {
  const summary = wallet === walletTwo ? traderTwo : traderOne;
  return {
    data_version: dataVersion,
    as_of_utc: "2026-05-31T23:59:59Z",
    wallet,
    summary,
    factor_breakdown:
      wallet === walletTwo
        ? [
            {
              factor_id: "crowd_fade",
              label: "Crowd fade",
              group: "crowd",
              raw_value: -0.03,
              z_score: -1.2,
              beta: 0.15,
              contribution: -0.0045,
              unit: "pts",
              higher_is_better: true,
            },
          ]
        : [
            {
              factor_id: "net_clv",
              label: "Net CLV",
              group: "skill",
              raw_value: 0.012,
              z_score: 1.4,
              beta: 0.35,
              contribution: 0.0042,
              unit: "pts",
              higher_is_better: true,
            },
            {
              factor_id: "entry_timing_edge",
              label: "Entry timing edge",
              group: "timing",
              raw_value: 0.08,
              z_score: null,
              beta: 0.11,
              contribution: 0.0012,
              unit: "pts",
              higher_is_better: true,
            },
            {
              factor_id: "stake_consistency",
              label: "Stake consistency",
              group: "sizing",
              raw_value: 0.7,
              z_score: 0.5,
              beta: 0.2,
              contribution: 0.001,
              unit: "ratio",
              higher_is_better: true,
            },
            {
              factor_id: "max_drawdown",
              label: "Max drawdown",
              group: "risk",
              raw_value: 0.23,
              z_score: -0.5,
              beta: -0.08,
              contribution: -0.0017,
              unit: "ratio",
              higher_is_better: false,
            },
          ],
    league_breakdown: [
      {
        league: "epl",
        resolved_markets: 50,
        notional_usd: 40100,
        raw_roi: 0.09,
        shrunk_roi: 0.038,
        net_pnl_usd: 1500,
      },
      {
        league: "lal",
        resolved_markets: 14,
        notional_usd: 11100,
        raw_roi: null,
        shrunk_roi: null,
        net_pnl_usd: 330,
      },
    ],
    recent_markets: [
      {
        condition_id: "cond-1",
        instrument_id: instrumentId,
        match_key: "epl-bou-ars-2026-05-01",
        league: "epl",
        leg: "home",
        token_symbol: "BOU-YES",
        phase: "in_play",
        net_tokens: 120,
        notional_usd: 840,
        avg_exec_price: 0.62,
        clv: 0.018,
        realized_pnl_usd: 44.2,
        settled: true,
        last_trade_ts_utc: "2026-05-01T19:30:00Z",
      },
      {
        condition_id: "cond-2",
        instrument_id: null,
        match_key: "lal-rma-bar-2026-05-02",
        league: "lal",
        leg: null,
        token_symbol: "RMA-YES",
        phase: "unknown",
        net_tokens: 30,
        notional_usd: 210,
        avg_exec_price: null,
        clv: null,
        realized_pnl_usd: null,
        settled: false,
        last_trade_ts_utc: null,
      },
    ],
  };
}

const modelBody = {
  data_version: dataVersion,
  estimator: "elastic_net",
  target: "forward_roi",
  l2_alpha: 0.05,
  l1_ratio: 0.5,
  split_mode: "walk_forward",
  train_window: { start_utc: "2024-10-01T00:00:00Z", end_utc: "2026-05-31T23:59:59Z" },
  holdout_window: { start_utc: "2026-06-01T00:00:00Z", end_utc: "2026-09-30T23:59:59Z" },
  right_censored_excluded_count: 12,
  train_metrics: {
    n_obs: 5200,
    n_traders: 190,
    n_markets: 720,
    r2: 0.21,
    ic_spearman: 0.34,
    top_decile_spread: 0.052,
    hit_rate: 0.57,
  },
  holdout_metrics: {
    n_obs: 1300,
    n_traders: 140,
    n_markets: 180,
    r2: null,
    ic_spearman: null,
    top_decile_spread: null,
    hit_rate: null,
  },
  coefficients: [
    {
      factor_id: "net_clv",
      label: "Net CLV",
      group: "skill",
      beta: 0.35,
      se: 0.05,
      t_stat: 7,
      p_value_approx: 0,
      normalized_weight_pct: 18.5,
    },
    {
      factor_id: "max_drawdown",
      label: "Max drawdown",
      group: "risk",
      beta: -0.08,
      se: null,
      t_stat: null,
      p_value_approx: null,
      normalized_weight_pct: 6,
    },
  ],
  fixed_effects: { league_epl: 0.012 },
};

const consensusBody = {
  data_version: dataVersion,
  as_of_utc: "2026-05-31T23:59:59Z",
  league: "epl",
  markets: [
    {
      condition_id: "cond-1",
      instrument_id: instrumentId,
      slug: "epl-bou-ars",
      question: "Bournemouth vs Arsenal — home win",
      match_key: "epl-bou-ars-2026-05-01",
      league: "epl",
      leg: "home",
      event_date_utc: "2026-05-01T00:00:00Z",
      phase: "pre_match",
      market_price_yes: 0.58,
      raw_crowd_prob: 0.64,
      skill_weighted_prob: 0.66,
      consensus_edge: 0.08,
      disagreement_index: 0.12,
      participating_top_traders: 7,
      settlement_value: null,
    },
    {
      condition_id: "cond-9",
      instrument_id: null,
      slug: null,
      question: null,
      match_key: null,
      league: null,
      leg: null,
      event_date_utc: null,
      phase: "unknown",
      market_price_yes: null,
      raw_crowd_prob: null,
      skill_weighted_prob: null,
      consensus_edge: null,
      disagreement_index: null,
      participating_top_traders: 0,
      settlement_value: null,
    },
  ],
};

type Handler = (url: string) => Response | Promise<Response>;

function stubFactors(overrides: Partial<Record<"top" | "monthly" | "profile" | "model" | "consensus", Handler>> = {}) {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url.includes("/api/factors/top-traders/monthly")) {
      return (overrides.monthly ?? (() => jsonResponse(monthlyTradersBody)))(url);
    }
    if (url.includes("/api/factors/top-traders")) {
      return (overrides.top ?? (() => jsonResponse(topTradersBody)))(url);
    }
    if (url.includes("/api/factors/traders/")) {
      const wallet = decodeURIComponent(
        url.split("/api/factors/traders/")[1].split("?")[0],
      );
      return (overrides.profile ?? ((w: string) => jsonResponse(profileBody(w))))(wallet);
    }
    if (url.includes("/api/factors/model")) {
      return (overrides.model ?? (() => jsonResponse(modelBody)))(url);
    }
    if (url.includes("/api/factors/consensus")) {
      return (overrides.consensus ?? (() => jsonResponse(consensusBody)))(url);
    }
    throw new Error(`Unexpected request in test: ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/factors"]}>
      <Routes>
        <Route path="/factors" element={<FactorsPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

/** Wait until a request whose URL contains every fragment has been issued. */
async function waitForCall(calls: string[], ...fragments: string[]) {
  await waitFor(() => {
    const hit = calls.find(
      (url) => url.includes("/api/factors/") && fragments.every((fragment) => url.includes(fragment)),
    );
    expect(hit, `no request matched ${fragments.join(" + ")}; calls: ${calls.join(", ")}`).toBeTruthy();
  });
}

describe("FactorsPage loading, empty and error states", () => {
  it("shows a loading skeleton while the ranking is in flight", () => {
    stubFactors({ top: () => new Promise<Response>(() => {}) });
    renderPage();
    expect(screen.getByText("Loading top traders")).toBeInTheDocument();
  });

  it("shows a retryable error when the ranking endpoint fails", async () => {
    stubFactors({
      top: () =>
        jsonResponse(
          { code: "factors_unavailable", message: "Factor panel artifact is missing" },
          503,
        ),
    });
    renderPage();
    expect(
      await screen.findByText("Top-trader ranking unavailable"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Factor panel artifact is missing \(factors_unavailable\)/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows explicit empty states when no trader or market clears the thresholds", async () => {
    stubFactors({
      top: () =>
        jsonResponse({
          ...topTradersBody,
          available_snapshots: [],
          traders: [],
        }),
      consensus: () => jsonResponse({ ...consensusBody, markets: [] }),
    });
    renderPage();
    expect(
      await screen.findByText("No ranked traders at this snapshot"),
    ).toBeInTheDocument();
    expect(screen.getByText("Select a trader")).toBeInTheDocument();
    expect(await screen.findByText("No consensus markets at this snapshot")).toBeInTheDocument();
  });
});

describe("FactorsPage top-trader workflow", () => {
  it("renders the leaderboard, factor decomposition, regression and consensus", async () => {
    const { calls } = stubFactors();
    renderPage();

    // Header provenance: the factor endpoint's data version and snapshot instant.
    expect(screen.getByText("Top-Trader Factor Model")).toBeInTheDocument();
    expect((await screen.findAllByText(/dv-factors-2/)).length).toBeGreaterThan(0);
    await waitFor(() =>
      expect(screen.getByTestId("as-of-utc").textContent).toContain(
        "2026-05-31 23:59:59 UTC",
      ),
    );

    // Panel A: the leaderboard renders both rows and defaults to the #1 wallet.
    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    expect(screen.getByRole("button", { name: `Inspect trader ${walletTwo}` })).toBeInTheDocument();
    await waitForCall(calls, `/traders/${walletOne}`, "metric=shrunk_roi");
    expect(calls.some((url) => url.includes("top-traders") && url.includes("top_k=50"))).toBe(
      true,
    );

    // Panel B: 18-factor decomposition grouped by family, league history and
    // market links into the Research Workspace chart.
    expect((await screen.findAllByText("Net CLV")).length).toBeGreaterThan(0);
    expect(screen.getByText("Entry timing edge")).toBeInTheDocument();
    expect(screen.getByText("Stake consistency")).toBeInTheDocument();
    expect(screen.getAllByText("Skill").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Max drawdown").length).toBeGreaterThan(0);
    // ``max_drawdown`` is stored as a 0–1 fraction and must render as a
    // percent, not as the raw fraction or an already-scaled percent.
    expect(screen.getByText("23.00%")).toBeInTheDocument();

    const leagueTable = screen.getByRole("table", { name: /league breakdown/i });
    expect(within(leagueTable).getByText("epl")).toBeInTheDocument();
    expect(within(leagueTable).getByText("9.00%")).toBeInTheDocument();
    expect(within(leagueTable).getByText("$1,500.00")).toBeInTheDocument();

    const marketLink = screen.getByRole("link", { name: "epl-bou-ars-2026-05-01" });
    expect(marketLink.getAttribute("href")).toBe(`/?instrument=${instrumentId}`);

    // Panel C: walk-forward vs holdout metrics, coefficients and consensus.
    expect(screen.getByText("Walk-forward train")).toBeInTheDocument();
    expect(screen.getByText("Out-of-sample holdout")).toBeInTheDocument();
    expect(screen.getByText("5,200")).toBeInTheDocument();
    expect(screen.getAllByText("18.50%").length).toBeGreaterThan(0);
    expect(screen.getByText(/league_epl/)).toBeInTheDocument();

    const consensusTable = screen.getByRole("table", {
      name: /smart-money consensus/i,
    });
    expect(
      within(consensusTable).getByText("Bournemouth vs Arsenal — home win"),
    ).toBeInTheDocument();
    expect(within(consensusTable).getByText("0.640")).toBeInTheDocument();
    expect(within(consensusTable).getByText("+0.080 pts")).toBeInTheDocument();
  });

  it("re-queries the ranking and the profile when the metric toggle changes", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    await waitForCall(calls, `/traders/${walletOne}`);

    await user.click(screen.getByRole("button", { name: "Realized Net PnL (USD)" }));
    await waitForCall(calls, "top-traders", "metric=net_pnl_usd");
    await waitForCall(calls, `/traders/${walletOne}`, "metric=net_pnl_usd");

    await user.click(screen.getByRole("button", { name: "Shrunk Closing Line Value" }));
    await waitForCall(calls, "top-traders", "metric=shrunk_clv");
    await waitForCall(calls, `/traders/${walletOne}`, "metric=shrunk_clv");

    // The toggle is a segmented control: exactly one option is pressed.
    expect(
      screen.getByRole("button", { name: "Shrunk Closing Line Value" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("button", { name: "Realized Net PnL (USD)" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("re-queries the point-in-time snapshot when the as-of selector changes", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    await user.selectOptions(
      screen.getByLabelText("As-of snapshot"),
      "2026-04-30T23:59:59Z",
    );

    await waitForCall(
      calls,
      "top-traders",
      `as_of=${encodeURIComponent("2026-04-30T23:59:59Z")}`,
    );
    await waitForCall(
      calls,
      `/traders/${walletOne}`,
      `as_of=${encodeURIComponent("2026-04-30T23:59:59Z")}`,
    );
    await waitForCall(
      calls,
      "/model",
      `as_of=${encodeURIComponent("2026-04-30T23:59:59Z")}`,
    );
    await waitForCall(
      calls,
      "/consensus",
      `as_of=${encodeURIComponent("2026-04-30T23:59:59Z")}`,
    );
  });

  it("accepts a custom ISO as-of instant and rejects a malformed one", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    const input = screen.getByLabelText("Custom as-of snapshot");

    // Values are pasted, not typed: per-key typing re-rendered the page ~50
    // times (2.5 s unloaded, 5.4 s under load). Only the final value matters here.
    await user.clear(input);
    await user.paste("not-a-date");
    await user.click(screen.getByRole("button", { name: "Apply as-of" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/ISO-8601/);
    expect(input).toHaveAttribute("aria-invalid", "true");

    // A naive local timestamp is rejected: the API and the chart are UTC only.
    await user.clear(input);
    await user.paste("2026-03-15T12:00:00");
    await user.click(screen.getByRole("button", { name: "Apply as-of" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/explicit Z or ±HH:MM/);
    expect(input).toHaveAttribute("aria-invalid", "true");

    await user.clear(input);
    await user.paste("2026-03-15T12:00:00Z");
    await user.click(screen.getByRole("button", { name: "Apply as-of" }));
    await waitForCall(
      calls,
      "top-traders",
      `as_of=${encodeURIComponent("2026-03-15T12:00:00.000Z")}`,
    );
    expect(screen.queryByRole("alert")).toBeNull();
    // The applied instant becomes a visible option, not a silent fallback.
    expect(
      (screen.getByLabelText("As-of snapshot") as HTMLSelectElement).value,
    ).toBe("2026-03-15T12:00:00.000Z");
  });

  it("loads the selected row's profile when a different trader is picked", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    await user.click(screen.getByRole("button", { name: `Inspect trader ${walletTwo}` }));

    await waitForCall(calls, `/traders/${walletTwo}`);
    expect(
      screen.getByRole("button", { name: `Inspect trader ${walletTwo}` }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("Crowd fade")).toBeInTheDocument();
    expect(screen.getByText("Crowd")).toBeInTheDocument();
  });

  it("filters the ranking and the consensus by league", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    await screen.findByRole("button", { name: `Inspect trader ${walletOne}` });
    await user.selectOptions(screen.getByLabelText("Filter by league"), "lal");

    await waitForCall(calls, "top-traders", "league=lal");
    await waitForCall(calls, "/consensus", "league=lal");
  });

  it("renders every null metric, factor and consensus field as not available", async () => {
    stubFactors();
    renderPage();

    const secondRow = (
      await screen.findByRole("button", { name: `Inspect trader ${walletTwo}` })
    ).closest("tr") as HTMLTableRowElement;
    expect(within(secondRow).getAllByText("not available").length).toBeGreaterThanOrEqual(4);
    expect(within(secondRow).queryByText("$0.00")).toBeNull();

    // The holdout fold has no stored metrics; each is explicit, not zero.
    const holdout = screen.getByRole("region", {
      name: "Out-of-sample holdout metrics",
    });
    expect(within(holdout).getByText("1,300")).toBeInTheDocument();
    expect(within(holdout).getAllByText("not available").length).toBeGreaterThanOrEqual(4);

    // The consensus row without prices keeps each cell explicit as well.
    const consensusCell = await screen.findByText("cond-9");
    const consensusRow = consensusCell.closest("tr") as HTMLTableRowElement;
    expect(within(consensusRow).getAllByText("not available").length).toBeGreaterThanOrEqual(4);
  });
});

describe("FactorsPage monthly leaderboards", () => {
  it("renders the cumulative months and inspects a row at its month end", async () => {
    const { calls } = stubFactors();
    renderPage();
    const user = userEvent.setup();

    expect(
      await screen.findByLabelText("Monthly leaderboard month end"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Monthly top-50 — cumulative from data start"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByLabelText("Monthly leaderboard month end")).getByRole(
        "option",
        { name: /2026-04/ },
      ),
    ).toBeInTheDocument();
    const row = await screen.findByRole("button", {
      name: `Inspect monthly trader ${walletOne}`,
    });

    await user.click(row);
    await waitForCall(
      calls,
      "top-traders",
      `as_of=${encodeURIComponent("2026-05-31T23:59:59Z")}`,
    );
    await waitForCall(
      calls,
      `/traders/${walletOne}`,
      `as_of=${encodeURIComponent("2026-05-31T23:59:59Z")}`,
    );
  });
});
