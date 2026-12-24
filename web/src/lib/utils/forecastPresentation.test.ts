import { describe, expect, it } from "vitest";
import type { ForecastRating, RaceSummary } from "$lib/types";
import {
  buildSeatOutcomeChart,
  buildStateMapData,
  colorForRating,
  controlProbabilities,
  controlProbability,
  marketAsOf,
  marketSignalTarget,
  marketSpread,
  NO_FORECAST_FILL,
  officeDisplayName,
  oneDecimal,
  partyClass,
  probabilityOneDecimal,
  raceShortLabel,
  ratingClass,
  SPLIT_HOLDOVER_FILL,
  summarizeStateForecast,
} from "./forecastPresentation";
import { SENATE_HOLDOVERS } from "./holdovers";

describe("forecast presentation utilities", () => {
  it("builds a stable seat-outcome chart including an empty state", () => {
    const empty = buildSeatOutcomeChart({});
    expect(empty.outcomes).toEqual([]);
    expect(empty.svgData.tieX).toBe(150);

    const chart = buildSeatOutcomeChart({ "52D-48R": 0.6, "51D-49R": 0.4 }, 51);
    expect(chart.outcomes.map((outcome) => outcome.dSeats)).toEqual([52, 51]);
    expect(chart.maxProbability).toBe(0.6);
    expect(chart.svgData.fillPath).toContain("Z");
    expect(chart.svgData.tieX).toBe(15);
  });

  it("formats market annotations", () => {
    expect(
      marketSignalTarget({ matched_to: "Alice", matched_party: "D" }),
    ).toBe("Alice (D)");
    expect(marketSpread({ yes_bid: 0.48, yes_ask: 0.52 })).toBe(
      "48.0% bid / 52.0% ask",
    );
    expect(marketSpread({ yes_bid: null, yes_ask: 0.52 })).toBeNull();
    expect(marketAsOf("not-a-date")).toBe("");
  });

  it("selects the most competitive state race for map summaries", () => {
    const races: RaceSummary[] = [
      {
        id: "tx-house-01-2026",
        title: "Texas House 1",
        office: "U.S. House",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: {
          predicted_winner_party: "Republican",
          party_probabilities: { Republican: 0.8, Democratic: 0.2 },
          win_probability: 0.8,
          rating: "likely_r",
          confidence: "medium",
          rationale: "Clear advantage.",
          based_on_poll_count: 1,
          generated_at: "2026-07-01T00:00:00Z",
          model: "test",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      },
      {
        id: "tx-house-02-2026",
        title: "Texas House 2",
        office: "U.S. House",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: {
          predicted_winner_party: "Democratic",
          party_probabilities: { Republican: 0.49, Democratic: 0.51 },
          win_probability: 0.51,
          rating: "tossup",
          confidence: "low",
          rationale: "Close race.",
          based_on_poll_count: 1,
          generated_at: "2026-07-01T00:00:00Z",
          model: "test",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      },
    ];

    const summary = summarizeStateForecast(races);
    expect(summary.primary?.id).toBe("tx-house-02-2026");
    expect(summary.competitiveCount).toBe(1);
    expect(summary.details[0]).toContain("Toss-up");
  });

  it("builds map colors and tooltips for governor holdovers and active races", () => {
    // Kentucky is intentionally absent from the race list: it's a holdover
    // (GOVERNOR_HOLDOVERS), with no 2026 race at all, so it should only be
    // populated by the holdover pass below, not the active-race pass.
    const races: RaceSummary[] = [
      {
        id: "tx-governor-2026",
        title: "Texas Governor",
        office: "Governor of Texas",
        state: "Texas",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: {
          predicted_winner_party: "Republican",
          party_probabilities: { Republican: 0.8, Democratic: 0.2 },
          win_probability: 0.8,
          margin_estimate: 12,
          rating: "safe_r",
          confidence: "high",
          rationale: "Strong Republican lean statewide.",
          key_reasons: [],
          market_signals: [],
          based_on_poll_count: 2,
          generated_at: "2026-07-01T00:00:00Z",
          model: "test",
          source_urls: [],
        },
      },
    ];

    const { colors, tooltips } = buildStateMapData(races, "governors");

    // Kentucky is a holdover (no 2026 election) per GOVERNOR_HOLDOVERS
    expect(tooltips.Kentucky.subtitle).toBe("No election in 2026");
    expect(colors.Kentucky).toBe("var(--color-holdover-d)");

    // Texas has an active forecasted race
    expect(colors.Texas).toBe("var(--color-safe-r)");
    expect(tooltips.Texas.badge).toBe("Safe R");
    expect(tooltips.Texas.details?.[0]).toContain("Projected: Republican");
    expect(tooltips.Texas.subtitle).toBe("2026 Governor Race");
    expect(tooltips.Texas.details?.[1]).toBe(
      "Est. Margin: Republican +12.0 pts",
    );
  });

  it("uses the races' cycle year, names the margin's leader, and separates split holdovers", () => {
    const races: RaceSummary[] = [
      {
        id: "ga-senate-2028",
        title: "Georgia Senate",
        office: "U.S. Senate",
        state: "GA",
        election_date: "2028-11-07",
        updated_utc: "2028-07-01T00:00:00Z",
        candidates: [],
        forecast: {
          predicted_winner_name: "Jane Doe",
          predicted_winner_party: "Democratic",
          party_probabilities: { Democratic: 0.6, Republican: 0.4 },
          margin_estimate: 3.24,
          rating: "lean_d",
          confidence: "medium",
          rationale: "",
          key_reasons: [],
          based_on_poll_count: 1,
          generated_at: "2028-07-01T00:00:00Z",
        },
      } as unknown as RaceSummary,
      {
        id: "oh-senate-2028",
        title: "Ohio Senate",
        office: "U.S. Senate",
        state: "Ohio",
        election_date: "2028-11-07",
        updated_utc: "2028-07-01T00:00:00Z",
        candidates: [],
      },
    ];
    const { colors, tooltips } = buildStateMapData(races, "senate");
    expect(tooltips.Georgia.subtitle).toBe("2028 Senate Election");
    expect(tooltips.Georgia.details).toContain(
      "Est. Margin: Jane Doe (D) +3.2 pts",
    );
    expect(colors.Ohio).toBe(NO_FORECAST_FILL);
    expect(tooltips.Ohio.badge).toBe("No forecast yet");
    const splitState = Object.entries(SENATE_HOLDOVERS).find(
      ([state, seats]) => seats.length === 2 && seats[0] !== seats[1] && state,
    )?.[0];
    if (splitState) expect(colors[splitState]).toBe(SPLIT_HOLDOVER_FILL);
  });

  it("builds a distinct no-forecast placeholder for house races without a forecast", () => {
    const races: RaceSummary[] = [
      {
        id: "ca-house-01-2026",
        title: "California House 1",
        office: "U.S. House",
        state: "California",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
      },
    ];

    const { colors, tooltips } = buildStateMapData(races, "house");
    expect(colors.California).toBe(NO_FORECAST_FILL);
    expect(colors.California).not.toBe("var(--color-tossup)");
    expect(tooltips.California.badge).toBe("0/1 Forecasted");
  });

  it("labels a forecasted House state's closest race without calling every state a bellwether", () => {
    const races: RaceSummary[] = [
      {
        id: "tx-house-01-2026",
        title: "Texas House 1",
        office: "U.S. House",
        state: "Texas",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: {
          predicted_winner_party: "Republican",
          party_probabilities: { Republican: 0.8, Democratic: 0.2 },
          win_probability: 0.8,
          rating: "likely_r",
          confidence: "medium",
          rationale: "Clear advantage.",
          based_on_poll_count: 1,
          generated_at: "2026-07-01T00:00:00Z",
          model: "test",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      },
    ];

    const { tooltips } = buildStateMapData(races, "house");
    expect(tooltips.Texas.badge).toBe("Closest race: Likely R");
    expect(tooltips.Texas.badge).not.toContain("bellwether");
  });

  it("colors a state by party control, not a same-party contest's candidate rating", () => {
    const forecast = (
      rating: "tossup" | "likely_d",
      party_probabilities: Record<string, number>,
    ) => ({
      predicted_winner_party: "Democratic",
      party_probabilities,
      win_probability: 0.54,
      rating,
      confidence: "medium" as const,
      rationale: "",
      based_on_poll_count: 1,
      generated_at: "2026-07-01T00:00:00Z",
      model: "test",
      source_urls: [],
      key_reasons: [],
      market_signals: [],
    });
    const races: RaceSummary[] = [
      {
        id: "ca-house-07-2026",
        title: "California House 7",
        office: "U.S. House",
        state: "California",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: forecast("tossup", { Democratic: 1 }),
      },
      {
        id: "ca-house-13-2026",
        title: "California House 13",
        office: "U.S. House",
        state: "California",
        election_date: "2026-11-03",
        updated_utc: "2026-07-01T00:00:00Z",
        candidates: [],
        forecast: forecast("likely_d", { Democratic: 0.85, Republican: 0.15 }),
      },
    ];

    const { colors, tooltips } = buildStateMapData(races, "house");
    expect(colors.California).toBe("var(--color-likely-d)");
    expect(tooltips.California.badge).toBe("Closest race: Likely D");
    expect(tooltips.California.details).toContain(
      "0 competitive forecasted seats",
    );
  });
});

it("never shows certainty in a map tooltip", () => {
  const race = {
    id: "tx-senate-2026",
    office: "U.S. Senate",
    state: "Texas",
    election_date: "2026-11-03",
    candidates: [],
    forecast: {
      predicted_winner_party: "Republican",
      win_probability: 0.996,
      rating: "safe_r",
    },
  } as unknown as RaceSummary;

  const { tooltips } = buildStateMapData([race], "senate");
  expect(tooltips.Texas.details?.[0]).toBe(
    "Projected: Republican (>99% prob.)",
  );
  expect(summarizeStateForecast([race]).details[0]).toContain(", >99% R");
});

describe("partyClass", () => {
  it.each([
    ["Democratic", "blue"],
    ["Republican", "red"],
  ])("colours %s with the %s ramp", (party, hue) => {
    expect(partyClass(party)).toContain(hue);
  });

  it.each(["Independent", "Libertarian", "", "democratic"])(
    "falls back to muted text for %j",
    (party) => {
      expect(partyClass(party)).toBe("text-content-muted");
    },
  );

  it("gives every recognised party a dark-mode variant", () => {
    expect(partyClass("Democratic")).toContain("dark:");
    expect(partyClass("Republican")).toContain("dark:");
  });
});

describe("ratingClass", () => {
  it.each(["safe_d", "likely_d", "lean_d", "tilt_d"])(
    "treats %s as a Democratic rating",
    (rating) => {
      expect(ratingClass(rating as ForecastRating)).toContain("blue");
    },
  );

  it.each(["safe_r", "likely_r", "lean_r", "tilt_r"])(
    "treats %s as a Republican rating",
    (rating) => {
      expect(ratingClass(rating as ForecastRating)).toContain("red");
    },
  );

  it.each(["tossup", "other"])("treats %s as neutral", (rating) => {
    expect(ratingClass(rating as ForecastRating)).toContain("slate");
  });
});

describe("colorForRating", () => {
  it("maps a rating onto its CSS custom property", () => {
    expect(colorForRating("safe_d" as ForecastRating)).toBe(
      "var(--color-safe-d)",
    );
  });

  it("leaves a single-word rating unhyphenated", () => {
    expect(colorForRating("tossup" as ForecastRating)).toBe(
      "var(--color-tossup)",
    );
  });

  // Only the first underscore is replaced, which is fine for the current
  // vocabulary but worth pinning in case a three-part rating is ever added.
  it("replaces only the first underscore", () => {
    expect(colorForRating("a_b_c" as ForecastRating)).toBe(
      "var(--color-a-b_c)",
    );
  });
});

describe("probabilityOneDecimal", () => {
  it.each([
    [undefined, "n/a"],
    [null, "n/a"],
  ])("renders %s as n/a", (value, expected) => {
    expect(probabilityOneDecimal(value as number | null | undefined)).toBe(
      expected,
    );
  });

  // Unlike `probability`, this one does not clamp — it is used for market
  // quotes, where an exact 100.0% bid is a real thing to display.
  it.each([
    [0.5, "50.0%"],
    [0.6745, "67.5%"],
    [1, "100.0%"],
    [0, "0.0%"],
  ])("formats %s as %s", (value, expected) => {
    expect(probabilityOneDecimal(value)).toBe(expected);
  });
});

describe("marketSignalTarget", () => {
  it("annotates the party when it differs from the matched name", () => {
    expect(
      marketSignalTarget({
        matched_to: "Jane Doe",
        matched_party: "Democratic",
      }),
    ).toBe("Jane Doe (Democratic)");
  });

  it("omits a redundant party annotation", () => {
    expect(
      marketSignalTarget({
        matched_to: "Democratic",
        matched_party: "Democratic",
      }),
    ).toBe("Democratic");
  });

  it.each([undefined, ""])("omits an absent party (%j)", (party) => {
    expect(
      marketSignalTarget({ matched_to: "Jane Doe", matched_party: party }),
    ).toBe("Jane Doe");
  });
});

describe("marketSpread", () => {
  it("renders a bid/ask pair", () => {
    expect(marketSpread({ yes_bid: 0.42, yes_ask: 0.45 })).toBe(
      "42.0% bid / 45.0% ask",
    );
  });

  it.each([
    ["a missing bid", { yes_ask: 0.45 }],
    ["a missing ask", { yes_bid: 0.42 }],
    ["a null bid", { yes_bid: null, yes_ask: 0.45 }],
    ["neither side", {}],
  ])("returns null for %s", (_label, signal) => {
    expect(marketSpread(signal)).toBeNull();
  });

  // 0 is a legitimate quote, so the guard is a type check rather than
  // truthiness — a falsy check would hide a market priced at zero.
  it("renders a zero bid rather than treating it as missing", () => {
    expect(marketSpread({ yes_bid: 0, yes_ask: 0.05 })).toBe(
      "0.0% bid / 5.0% ask",
    );
  });
});

describe("marketAsOf", () => {
  it("formats a valid timestamp", () => {
    expect(marketAsOf("2026-01-15T00:00:00Z")).toMatch(/Jan/);
    expect(marketAsOf("2026-01-15T00:00:00Z")).toMatch(/2026/);
  });

  it.each([
    ["an empty string", ""],
    ["undefined", undefined],
    ["null", null],
    ["an unparseable value", "not-a-date"],
  ])("returns an empty string for %s", (_label, value) => {
    expect(marketAsOf(value as string | null | undefined)).toBe("");
  });
});

describe("oneDecimal", () => {
  it.each([
    [undefined, "n/a"],
    [null, "n/a"],
  ])("renders %s as n/a", (value, expected) => {
    expect(oneDecimal(value as number | null | undefined)).toBe(expected);
  });

  it.each([
    [1, "1.0"],
    [1.25, "1.3"],
    [1.24, "1.2"],
    [0, "0.0"],
    [-2.5, "-2.5"],
  ])("formats %s as %s", (value, expected) => {
    expect(oneDecimal(value)).toBe(expected);
  });
});

describe("display helpers", () => {
  it("formats a single control probability to one decimal", () => {
    expect(controlProbability(0.725)).toBe("72.5%");
    expect(controlProbability(0.275)).toBe("27.5%");
    expect(controlProbability(1)).toBe(">99.9%");
    expect(controlProbability(0)).toBe("<0.1%");
    expect(controlProbability(undefined)).toBe("n/a");
  });

  it("shows the second of a pair as 100 minus the first", () => {
    // Formatting each side on its own showed 0.3% / 99.8%.
    expect(controlProbabilities([0.0025, 0.9975])).toEqual(["0.3%", "99.7%"]);
    expect(controlProbabilities([0.725, 0.275])).toEqual(["72.5%", "27.5%"]);
    expect(controlProbabilities([0, 1])).toEqual(["<0.1%", ">99.9%"]);
    expect(controlProbabilities([1, 0])).toEqual([">99.9%", "<0.1%"]);
    expect(controlProbabilities([0.3, 0.1, 0.6])).toEqual([
      "30.0%",
      "10.0%",
      "60.0%",
    ]);
    // Values that do not cover every outcome are not complemented.
    expect(controlProbabilities([0.3, 0.3])).toEqual(["30.0%", "30.0%"]);
    expect(controlProbabilities([0.3, undefined])).toEqual(["30.0%", "n/a"]);
  });

  it("always sums a complementary pair to exactly 100.0 (brute force, 0.0001 steps)", () => {
    const parse = (text: string) => {
      if (text === "<0.1%") return { tenths: 0, bound: true };
      if (text === ">99.9%") return { tenths: 1000, bound: true };
      expect(text).toMatch(/^\d{1,2}\.\d%$/);
      return { tenths: Math.round(parseFloat(text) * 10), bound: false };
    };
    for (let step = 0; step <= 10000; step += 1) {
      const p = step / 10000;
      const [first, second] = controlProbabilities([p, 1 - p]).map(parse);
      expect(first.tenths + second.tenths, `p=${p}`).toBe(1000);
      expect(first.bound, `p=${p}`).toBe(second.bound);
    }
  });

  it("derives compact race labels from the race id", () => {
    expect(raceShortLabel({ id: "az-house-01-2026" })).toBe("AZ-01");
    expect(raceShortLabel({ id: "fl-house-6-2026" })).toBe("FL-06");
    expect(raceShortLabel({ id: "az-06-house-2026" })).toBe("AZ-06");
    expect(raceShortLabel({ id: "ak-house-2026" })).toBe("AK-AL");
    expect(raceShortLabel({ id: "tx-senate-2026" })).toBe("TX");
    expect(raceShortLabel({ id: "custom" })).toBeNull();
  });

  it("normalizes office names for compact subtitles", () => {
    expect(officeDisplayName("United States House of Representatives")).toBe(
      "U.S. House",
    );
    expect(officeDisplayName("U.S. Representative")).toBe("U.S. House");
    expect(officeDisplayName("United States Senate")).toBe("U.S. Senate");
    expect(officeDisplayName("Governor of Ohio")).toBe("Governor");
    expect(officeDisplayName("State Senate")).toBe("State Senate");
  });
});
