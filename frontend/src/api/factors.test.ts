import { describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import {
  normaliseFactorModelSummary,
  normaliseMarketConsensus,
  normaliseMonthlyTopTraders,
  normaliseTopTraders,
  normaliseTraderProfile,
} from "../api/normalise";

function response(status: number, body: unknown, statusText = ""): Response {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    text: async () => text,
  } as unknown as Response;
}

function mockFetch(result: Response | Promise<Response>) {
  const fetchMock = vi.fn().mockResolvedValue(result);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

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
    unit: "pct",
    higher_is_better: false,
    description: "Deepest peak-to-trough equity decline.",
  },
];

const traderRow = {
  rank: 1,
  wallet: "0xabc",
  metric: "shrunk_roi",
  metric_value: 0.042,
  shrunk_roi: 0.042,
  raw_roi: 0.11,
  net_pnl_usd: 1830.5,
  shrunk_clv: 0.012,
  raw_clv: 0.019,
  resolved_markets_count: 64,
  total_fills_count: 410,
  total_notional_usd: 51200.0,
  win_rate: 0.58,
  maker_share: 0.31,
  predicted_alpha: 0.9,
  confidence_score: 0.77,
  composite_skill_score: 0.66,
  normalized_weight: 0.04,
  best_league: "epl",
  best_leg: "home",
  best_price_bucket: "0.4-0.6",
  first_trade_ts_utc: "2025-08-01T10:00:00Z",
  last_trade_ts_utc: "2026-05-31T20:00:00Z",
  factors: { net_clv: 0.012, max_drawdown: 0.22 },
  factor_z_scores: { net_clv: 1.4, max_drawdown: -0.5 },
  factor_completeness: 0.95,
};

describe("factor model normalisers", () => {
  it("reads the top-traders envelope and its factor catalogue", () => {
    const result = normaliseTopTraders({
      data_version: "dv-1",
      as_of_utc: "2026-05-31T23:59:59Z",
      metric: "net_pnl_usd",
      top_k: 50,
      min_resolved_markets: 20,
      min_notional_usd: 1000,
      shrinkage_lambda: 30,
      league: "epl",
      available_snapshots: ["2026-04-30T23:59:59Z", "2026-05-31T23:59:59Z"],
      factor_definitions: factorDefinitions,
      traders: [traderRow],
    });

    expect(result.data_version).toBe("dv-1");
    expect(result.metric).toBe("net_pnl_usd");
    expect(result.top_k).toBe(50);
    expect(result.league).toBe("epl");
    expect(result.available_snapshots).toHaveLength(2);
    expect(result.factor_definitions.map((item) => item.id)).toEqual([
      "net_clv",
      "max_drawdown",
    ]);
    expect(result.factor_definitions[1].higher_is_better).toBe(false);
    expect(result.traders[0].wallet).toBe("0xabc");
    expect(result.traders[0].factors.net_clv).toBe(0.012);
    expect(result.traders[0].factor_z_scores.max_drawdown).toBe(-0.5);
  });

  it("keeps every missing skill metric null instead of inventing a number", () => {
    const result = normaliseTopTraders({
      metric: "shrunk_clv",
      traders: [
        {
          wallet: "0xthin",
          resolved_markets_count: 4,
          total_fills_count: 9,
          total_notional_usd: 120,
        },
      ],
    });
    const row = result.traders[0];

    expect(row.metric).toBe("shrunk_clv");
    expect(row.rank).toBe(1);
    expect(row.metric_value).toBeNull();
    expect(row.shrunk_roi).toBeNull();
    expect(row.raw_roi).toBeNull();
    expect(row.net_pnl_usd).toBeNull();
    expect(row.shrunk_clv).toBeNull();
    expect(row.raw_clv).toBeNull();
    expect(row.win_rate).toBeNull();
    expect(row.maker_share).toBeNull();
    expect(row.predicted_alpha).toBeNull();
    expect(row.confidence_score).toBeNull();
    expect(row.composite_skill_score).toBeNull();
    expect(row.normalized_weight).toBeNull();
    expect(row.factor_completeness).toBeNull();
    expect(row.best_league).toBeNull();
    expect(row.first_trade_ts_utc).toBeNull();
    expect(row.factors).toEqual({});
  });

  it("survives a bare array payload and an unknown ranking metric", () => {
    const result = normaliseTopTraders([
      { wallet: "0xa", metric: "sharpe", metric_value: null },
      { wallet: "0xb" },
    ]);
    expect(result.metric).toBe("shrunk_roi");
    expect(result.traders.map((row) => row.rank)).toEqual([1, 2]);
    expect(result.traders[0].metric).toBe("shrunk_roi");
    expect(result.traders[0].metric_value).toBeNull();
    expect(result.available_snapshots).toEqual([]);
    expect(result.factor_definitions).toEqual([]);
    expect(normaliseTopTraders(null).traders).toEqual([]);
  });

  it("reads a trader profile with factor, league and recent-market blocks", () => {
    const result = normaliseTraderProfile({
      data_version: "dv-2",
      as_of_utc: "2026-05-31T23:59:59Z",
      wallet: "0xabc",
      summary: traderRow,
      factor_breakdown: [
        {
          factor_id: "net_clv",
          label: "Net CLV",
          group: "skill",
          raw_value: 0.012,
          z_score: 1.4,
          beta: 0.33,
          contribution: 0.004,
          unit: "pts",
          higher_is_better: true,
        },
        {
          factor_id: "max_drawdown",
          label: "Max drawdown",
          group: "risk",
          raw_value: null,
          z_score: null,
          beta: -0.1,
          contribution: null,
          unit: "pct",
          higher_is_better: false,
        },
      ],
      league_breakdown: [
        {
          league: "epl",
          resolved_markets: 40,
          notional_usd: 30100,
          raw_roi: 0.13,
          shrunk_roi: 0.05,
          net_pnl_usd: 1200,
        },
      ],
      recent_markets: [
        {
          condition_id: "0xcond",
          instrument_id: "epl-x-YES.POLYMARKET",
          match_key: "epl:x:y",
          league: "epl",
          leg: "home",
          token_symbol: "YES",
          phase: "pre_match",
          net_tokens: 120,
          notional_usd: 60,
          avg_exec_price: 0.5,
          clv: 0.02,
          realized_pnl_usd: 4.5,
          settled: true,
          last_trade_ts_utc: "2026-05-01T11:00:00Z",
        },
      ],
    });

    expect(result.wallet).toBe("0xabc");
    expect(result.summary.wallet).toBe("0xabc");
    expect(result.factor_breakdown).toHaveLength(2);
    expect(result.factor_breakdown[1].higher_is_better).toBe(false);
    expect(result.factor_breakdown[1].raw_value).toBeNull();
    expect(result.factor_breakdown[1].contribution).toBeNull();
    expect(result.league_breakdown[0]).toEqual({
      league: "epl",
      resolved_markets: 40,
      notional_usd: 30100,
      raw_roi: 0.13,
      shrunk_roi: 0.05,
      net_pnl_usd: 1200,
    });
    expect(result.recent_markets[0].settled).toBe(true);
    expect(result.recent_markets[0].avg_exec_price).toBe(0.5);
  });

  it("never back-fills a missing profile market metric", () => {
    const result = normaliseTraderProfile({
      wallet: "0xabc",
      recent_markets: [{ condition_id: "0xcond", token_symbol: "YES" }],
      league_breakdown: [{ league: "epl" }],
    });
    expect(result.recent_markets[0].avg_exec_price).toBeNull();
    expect(result.recent_markets[0].clv).toBeNull();
    expect(result.recent_markets[0].realized_pnl_usd).toBeNull();
    expect(result.recent_markets[0].last_trade_ts_utc).toBeNull();
    expect(result.recent_markets[0].instrument_id).toBeNull();
    expect(result.recent_markets[0].phase).toBe("unknown");
    expect(result.recent_markets[0].settled).toBe(false);
    expect(result.league_breakdown[0].raw_roi).toBeNull();
    expect(result.league_breakdown[0].shrunk_roi).toBeNull();
    expect(result.summary.wallet).toBe("0xabc");
    expect(result.factor_breakdown).toEqual([]);
  });

  it("reads the factor model summary, including null regression diagnostics", () => {
    const result = normaliseFactorModelSummary({
      data_version: "dv-3",
      estimator: "elastic_net",
      target: "logit_shrunk_roi",
      l2_alpha: 0.05,
      l1_ratio: 0.3,
      split_mode: "walk_forward",
      train_window: { start_utc: null, end_utc: "2026-05-31T23:59:59Z" },
      holdout_window: { start_utc: "2026-06-01T00:00:00Z", end_utc: "2026-09-30T23:59:59Z" },
      right_censored_excluded_count: 7,
      train_metrics: {
        n_obs: 1200,
        n_traders: 50,
        n_markets: 640,
        r2: 0.18,
        ic_spearman: 0.21,
        top_decile_spread: 0.031,
        hit_rate: 0.57,
      },
      holdout_metrics: {
        n_obs: 300,
        n_traders: 50,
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
          beta: 0.42,
          se: 0.08,
          t_stat: 5.25,
          p_value_approx: 0.0001,
          normalized_weight_pct: 18.5,
        },
        {
          factor_id: "max_drawdown",
          label: "Max drawdown",
          group: "risk",
          beta: -0.2,
          se: null,
          t_stat: null,
          p_value_approx: null,
          normalized_weight_pct: 6.5,
        },
      ],
      fixed_effects: { league_epl: 0.04, leg_away: -0.02, unknown: null },
    });

    expect(result.estimator).toBe("elastic_net");
    expect(result.train_window.start_utc).toBeNull();
    expect(result.holdout_window.start_utc).toBe("2026-06-01T00:00:00Z");
    expect(result.train_metrics.r2).toBe(0.18);
    expect(result.holdout_metrics.r2).toBeNull();
    expect(result.holdout_metrics.ic_spearman).toBeNull();
    expect(result.holdout_metrics.top_decile_spread).toBeNull();
    expect(result.holdout_metrics.hit_rate).toBeNull();
    expect(result.coefficients[0].beta).toBe(0.42);
    expect(result.coefficients[1].se).toBeNull();
    expect(result.coefficients[1].t_stat).toBeNull();
    expect(result.fixed_effects).toEqual({ league_epl: 0.04, leg_away: -0.02 });
    expect(normaliseFactorModelSummary({}).coefficients).toEqual([]);
    expect(normaliseFactorModelSummary({}).holdout_metrics.r2).toBeNull();
  });

  it("reads market consensus rows and leaves unpriced edges null", () => {
    const result = normaliseMarketConsensus({
      data_version: "dv-4",
      as_of_utc: "2026-05-31T23:59:59Z",
      league: "epl",
      markets: [
        {
          condition_id: "0xcond",
          instrument_id: "epl-x-YES.POLYMARKET",
          slug: "epl-x-y",
          question: "Will X beat Y?",
          match_key: "epl:x:y",
          league: "epl",
          leg: "home",
          event_date_utc: "2026-05-02T00:00:00Z",
          phase: "pre_match",
          market_price_yes: 0.54,
          raw_crowd_prob: 0.52,
          skill_weighted_prob: 0.58,
          consensus_edge: 0.04,
          disagreement_index: 0.12,
          participating_top_traders: 11,
          settlement_value: null,
        },
        {
          condition_id: "0xother",
          token_symbol_missing: true,
          phase: "unknown",
        },
      ],
    });

    expect(result.league).toBe("epl");
    expect(result.markets[0].consensus_edge).toBe(0.04);
    expect(result.markets[0].participating_top_traders).toBe(11);
    expect(result.markets[0].settlement_value).toBeNull();
    expect(result.markets[1].market_price_yes).toBeNull();
    expect(result.markets[1].raw_crowd_prob).toBeNull();
    expect(result.markets[1].skill_weighted_prob).toBeNull();
    expect(result.markets[1].consensus_edge).toBeNull();
    expect(result.markets[1].disagreement_index).toBeNull();
    expect(result.markets[1].question).toBeNull();
    expect(result.markets[1].participating_top_traders).toBe(0);
    expect(normaliseMarketConsensus(null).markets).toEqual([]);
  });
});

describe("factor model client methods", () => {
  it("serialises the top-traders query and drops unset parameters", async () => {
    const fetchMock = mockFetch(response(200, { metric: "shrunk_roi", traders: [] }));
    await api.topTraders({
      as_of: "2026-05-31T23:59:59Z",
      metric: "net_pnl_usd",
      top_k: 25,
      min_resolved_markets: 10,
      min_notional_usd: 500,
      league: "epl",
      include_maker: true,
      include_taker: undefined,
    });
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      "/api/factors/top-traders?as_of=2026-05-31T23%3A59%3A59Z&metric=net_pnl_usd" +
        "&top_k=25&min_resolved_markets=10&min_notional_usd=500&league=epl&include_maker=true",
    );
    expect(init.method).toBe("GET");
    expect(init.body).toBeUndefined();
  });

  it("sends no query string for the default top-traders request", async () => {
    const fetchMock = mockFetch(response(200, { traders: [] }));
    await api.topTraders();
    expect(fetchMock.mock.calls[0][0]).toBe("/api/factors/top-traders");
  });

  it("encodes the wallet path segment on the trader profile", async () => {
    const fetchMock = mockFetch(response(200, { wallet: "0x/a b" }));
    const result = await api.traderProfile("0x/a b", { metric: "shrunk_clv" });
    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/factors/traders/0x%2Fa%20b?metric=shrunk_clv",
    );
    expect(result.wallet).toBe("0x/a b");
  });

  it("normalises the factor model summary", async () => {
    const fetchMock = mockFetch(
      response(200, { estimator: "elastic_net", coefficients: [] }),
    );
    const result = await api.factorModel({ as_of: "2026-05-31", target: "logit_shrunk_roi" });
    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/factors/model?as_of=2026-05-31&target=logit_shrunk_roi",
    );
    expect(result.estimator).toBe("elastic_net");
    expect(result.coefficients).toEqual([]);
  });

  it("serialises the consensus filters", async () => {
    const fetchMock = mockFetch(response(200, { markets: [] }));
    await api.factorConsensus({
      as_of: "2026-05-31",
      league: "epl",
      condition_id: "0xcond",
      limit: 50,
    });
    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/factors/consensus?as_of=2026-05-31&league=epl&condition_id=0xcond&limit=50",
    );
  });

  it("forwards the abort signal to every factor request", async () => {
    const controller = new AbortController();
    const fetchMock = mockFetch(response(200, {}));
    await api.topTraders({}, controller.signal);
    await api.traderProfile("0xabc", {}, controller.signal);
    await api.factorModel({}, controller.signal);
    await api.factorConsensus({}, controller.signal);
    for (const call of fetchMock.mock.calls) {
      expect((call[1] as RequestInit).signal).toBe(controller.signal);
    }
  });

  it("surfaces a 422 validation error from the factor routes", async () => {
    mockFetch(
      response(422, {
        code: "invalid_parameter",
        message: "metric must be one of shrunk_roi, net_pnl_usd, shrunk_clv",
        details: { path: "metric" },
      }),
    );
    await expect(api.topTraders({ metric: "sharpe" as never })).rejects.toMatchObject({
      code: "invalid_parameter",
      status: 422,
      details: { path: "metric" },
    });
  });
});


describe("monthly cumulative leaderboards", () => {
  it("normalises every month and keeps absent metrics explicit", () => {
    const result = normaliseMonthlyTopTraders({
      data_version: "dv-1",
      source: "stored",
      window_start_utc: "2024-10-08T15:52:23Z",
      window_end_utc: "2026-10-04T23:59:28Z",
      metric: "shrunk_roi",
      top_k: 50,
      min_resolved_markets: 20,
      min_notional_usd: 1000,
      shrinkage_lambda: 30,
      months: [
        {
          month: "2024-10",
          month_start_utc: "2024-10-01T00:00:00Z",
          month_end_utc: "2024-10-31T23:59:59.999999Z",
          as_of_utc: "2024-10-31T23:59:59.999999Z",
          window_start_utc: "2024-10-08T15:52:23Z",
          traders: [
            {
              rank: 1,
              wallet: "0xabc",
              metric: "shrunk_roi",
              metric_value: 0.12,
              shrunk_roi: 0.12,
              net_pnl_usd: 100,
              resolved_markets_count: 25,
              total_fills_count: 40,
              total_notional_usd: 2000,
              win_rate: null,
              last_trade_ts_utc: "2024-10-31T12:00:00Z",
            },
          ],
        },
        {
          month: "2024-11",
          as_of_utc: "2024-11-30T23:59:59.999999Z",
          month_start_utc: "2024-11-01T00:00:00Z",
          window_start_utc: "2024-10-08T15:52:23Z",
          traders: [],
        },
      ],
    });

    expect(result.months.map((month) => month.month)).toEqual([
      "2024-10",
      "2024-11",
    ]);
    expect(result.months[0].traders[0].rank).toBe(1);
    expect(result.months[0].traders[0].win_rate).toBeNull();
    expect(result.months[0].traders[0].last_trade_ts_utc).toBe(
      "2024-10-31T12:00:00Z",
    );
    expect(result.months[1].traders).toEqual([]);
    expect(result.months[1].month_end_utc).toBe(
      "2024-11-30T23:59:59.999999Z",
    );
    expect(normaliseMonthlyTopTraders(null).months).toEqual([]);
  });

  it("serialises the monthly query and forwards the abort signal", async () => {
    const controller = new AbortController();
    const fetchMock = mockFetch(response(200, { months: [] }));
    await api.topTradersMonthly(
      {
        metric: "net_pnl_usd",
        top_k: 50,
        min_resolved_markets: 20,
        min_notional_usd: 1000,
      },
      controller.signal,
    );
    expect(fetchMock.mock.calls[0][0]).toBe(
      "/api/factors/top-traders/monthly?metric=net_pnl_usd&top_k=50" +
        "&min_resolved_markets=20&min_notional_usd=1000",
    );
    expect((fetchMock.mock.calls[0][1] as RequestInit).signal).toBe(
      controller.signal,
    );
  });

  it("normalises a v2 row with notional shrinkage, timing bands and sharp flags", () => {
    const result = normaliseMonthlyTopTraders({
      data_version: "dv-2",
      metric: "shrunk_roi",
      active_only: true,
      cohort: "a3_whale_sharp",
      months: [
        {
          month: "2026-10",
          as_of_utc: "2026-10-31T23:59:59Z",
          traders: [
            {
              rank: 1,
              wallet: "0xwhale",
              notional_shrunk_roi: 0.081,
              days_since_last_trade: 4,
              active_within_31d: true,
              active_in_month: true,
              pre_kickoff_roi: 0.12,
              in_play_roi: null,
              no_buy_notional_share: 0.42,
              mid_band_notional_share: 0.31,
              clv_coverage_ratio: 0.78,
              is_a2_scalable_sharp: true,
              is_a3_whale_sharp: true,
            },
          ],
        },
      ],
    });

    expect(result.active_only).toBe(true);
    expect(result.cohort).toBe("a3_whale_sharp");
    expect(result.months[0].traders[0]).toMatchObject({
      notional_shrunk_roi: 0.081,
      days_since_last_trade: 4,
      active_within_31d: true,
      active_in_month: true,
      pre_kickoff_roi: 0.12,
      in_play_roi: null,
      no_buy_notional_share: 0.42,
      mid_band_notional_share: 0.31,
      clv_coverage_ratio: 0.78,
      is_a2_scalable_sharp: true,
      is_a3_whale_sharp: true,
    });
  });

  it("defaults the v2-only fields on a v1 row without inventing ROIs", () => {
    const result = normaliseMonthlyTopTraders({
      months: [{ month: "2024-10", traders: [{ rank: 2, wallet: "0xv1" }] }],
    });
    const row = result.months[0].traders[0];

    expect(result.active_only).toBe(false);
    expect(result.cohort).toBe("all");
    expect(row.notional_shrunk_roi).toBeNull();
    expect(row.days_since_last_trade).toBeNull();
    expect(row.pre_kickoff_roi).toBeNull();
    expect(row.in_play_roi).toBeNull();
    expect(row.active_within_31d).toBe(false);
    expect(row.active_in_month).toBe(false);
    expect(row.is_a2_scalable_sharp).toBe(false);
    expect(row.is_a3_whale_sharp).toBe(false);
    expect(row.no_buy_notional_share).toBe(0);
    expect(row.mid_band_notional_share).toBe(0);
    expect(row.clv_coverage_ratio).toBe(0);
  });

  it("serialises the active filter only when true and omits the all cohort", async () => {
    const fetchMock = mockFetch(response(200, { months: [] }));
    await api.topTradersMonthly({ metric: "shrunk_roi", active_only: false });
    await api.topTradersMonthly({ cohort: "all" });
    await api.topTradersMonthly({
      active_only: true,
      cohort: "a2_scalable_sharp",
    });

    const urls = fetchMock.mock.calls.map((call) => call[0] as string);
    expect(urls[0]).toBe("/api/factors/top-traders/monthly?metric=shrunk_roi");
    expect(urls[1]).toBe("/api/factors/top-traders/monthly");
    expect(urls[2]).toBe(
      "/api/factors/top-traders/monthly?active_only=true&cohort=a2_scalable_sharp",
    );
  });

  it("falls back to all for an unknown cohort", () => {
    expect(normaliseMonthlyTopTraders({ cohort: "bogus" }).cohort).toBe("all");
    expect(normaliseMonthlyTopTraders({ cohort: null }).cohort).toBe("all");
  });
});
