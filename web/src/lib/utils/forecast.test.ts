import { describe, expect, it } from "vitest";
import type { ForecastRating, RaceSummary } from "$lib/types";
import {
  aggregateForecasts,
  controlRating,
  filterForecastRaces,
  samePartyContestParty,
  getControlRelevanceScore,
  getMostLikelySeatOutcome,
  isRaceInForecastTab,
  FORECAST_RATING_ORDER,
  electionCycleYear,
  ratingSortIndex,
  ratingCompetitiveness,
  officeGroup,
  fallbackPartyForRace,
  parseForecastTab,
  groupSeatDistribution,
  normalizeForecastParty,
  forecastWinnerParty,
  formatRating,
  getRaceState,
  raceHref,
  resolveControlParty,
  sortForecastRaces,
  type ForecastRace,
} from "./forecast";

const baseRace = {
  election_date: "2026-11-03",
  updated_utc: "2026-06-20T00:00:00Z",
  candidates: [],
};

describe("forecast utilities", () => {
  it("normalizes forecast parties correctly including fallbacks", () => {
    expect(normalizeForecastParty("Democratic")).toBe("Democratic");
    expect(normalizeForecastParty("Republican")).toBe("Republican");

    // Null party with probabilities
    expect(
      normalizeForecastParty(null, { Democratic: 0.53, Republican: 0.47 }),
    ).toBe("Democratic");
    expect(
      normalizeForecastParty(null, { Democratic: 0.45, Republican: 0.55 }),
    ).toBe("Republican");

    // No party or probability data: the winner is unknown, bucketed as Other.
    expect(normalizeForecastParty(null)).toBe("Other");
  });

  it("never folds a favored non-major party into Democratic or Republican", () => {
    expect(normalizeForecastParty("Independent")).toBe("Other");
    expect(forecastWinnerParty("Independent")).toBe("Other");
    expect(
      forecastWinnerParty(null, {
        Independent: 0.55,
        Republican: 0.35,
        Democratic: 0.1,
      }),
    ).toBe("Other");
    expect(
      forecastWinnerParty("Unknown", { Democratic: 0.2, Republican: 0.8 }),
    ).toBe("Republican");
    expect(forecastWinnerParty(null, null)).toBeNull();
    expect(
      forecastWinnerParty("", { Democratic: 0.5, Republican: 0.5 }),
    ).toBeNull();
  });

  it("counts a favored independent as Other and credits partyless forecasts to the seat holder", () => {
    const base = {
      office: "U.S. Senate",
      election_date: "2026-11-03",
      updated_utc: "2026-06-20T00:00:00Z",
      candidates: [{ name: "Inc", party: "Republican", incumbent: true }],
    };
    const aggregate = aggregateForecasts(
      [
        {
          ...base,
          id: "ne-senate-2026",
          title: "Nebraska Senate",
          forecast: {
            rating: "other",
            predicted_winner_party: "Independent",
            party_probabilities: { Independent: 0.52, Republican: 0.48 },
          },
        } as unknown as RaceSummary,
        {
          ...base,
          id: "tx-senate-2026",
          state: "TX",
          title: "Texas Senate",
          forecast: { rating: "tossup" },
        } as unknown as RaceSummary,
      ],
      "senate",
    );
    const fromHoldovers = aggregateForecasts([], "senate").projected;
    expect(aggregate.uncountedForecasts).toBe(0);
    expect(aggregate.races).toHaveLength(2);
    expect(aggregate.projected.Other).toBe((fromHoldovers.Other ?? 0) + 1);
    // The Texas toss-up names no party, so — like an unforecasted race and like
    // shared/forecast_summary.py — the seat counts for its current holder. The
    // Independent favorite is never folded into the Republican count.
    expect(aggregate.projected.Republican).toBe(
      (fromHoldovers.Republican ?? 0) + 1,
    );
  });

  it("canonicalizes abbreviated race states", () => {
    expect(
      getRaceState({
        ...baseRace,
        id: "x",
        title: "T",
        state: "TX",
      } as RaceSummary),
    ).toBe("Texas");
    expect(
      getRaceState({
        ...baseRace,
        id: "tx-senate-2026",
        title: "T",
      } as RaceSummary),
    ).toBe("Texas");
  });

  it("classifies race offices", () => {
    expect(
      officeGroup({
        ...baseRace,
        id: "ga-senate-2026",
        office: "United States Senate",
      }),
    ).toBe("senate");
    expect(
      officeGroup({
        ...baseRace,
        id: "ga-governor-2026",
        office: "Governor of Georgia",
      }),
    ).toBe("governors");
    expect(
      officeGroup({
        ...baseRace,
        id: "ga-house-01-2026",
        office: "United States House",
      }),
    ).toBe("house");
  });

  it("parses URL tab parameters with a house default", () => {
    expect(parseForecastTab("senate")).toBe("senate");
    expect(parseForecastTab("governors")).toBe("governors");
    expect(parseForecastTab("bad-value")).toBe("house");
    expect(parseForecastTab(null)).toBe("house");
  });

  it("accepts the spellings people type for a tab", () => {
    expect(parseForecastTab("governor")).toBe("governors");
    expect(parseForecastTab("Governors")).toBe("governors");
    expect(parseForecastTab(" gov ")).toBe("governors");
    expect(parseForecastTab("SENATE")).toBe("senate");
  });

  it("aggregates senate forecasts with holdover baseline", () => {
    const races: RaceSummary[] = [
      {
        ...baseRace,
        id: "ga-senate-2026",
        office: "United States Senate",
        forecast: {
          predicted_winner_name: "Alice",
          predicted_winner_party: "Democratic",
          win_probability: 0.57,
          party_probabilities: { Democratic: 0.57, Republican: 0.43 },
          margin_estimate: 1.2,
          rating: "tilt_d",
          confidence: "medium",
          rationale: "Narrow advantage.",
          based_on_poll_count: 1,
          generated_at: "2026-06-20T00:00:00Z",
          model: "openai/gpt-5.4",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      },
    ];

    const aggregate = aggregateForecasts(races, "senate");
    expect(aggregate.projected.Democratic).toBe(36);
    expect(aggregate.projected.Republican).toBe(32);
    expect(aggregate.ratingCounts.tilt_d).toBe(1);
  });

  it("excludes Indiana governor from 2026 governor control aggregation", () => {
    const races: RaceSummary[] = [
      {
        ...baseRace,
        id: "in-governor-2026",
        office: "Governor of Indiana",
        forecast: {
          predicted_winner_party: "Republican",
          party_probabilities: { Republican: 0.9 },
          rating: "safe_r",
          confidence: "low",
          rationale: "Invalid cycle fixture.",
          based_on_poll_count: 0,
          generated_at: "2026-06-20T00:00:00Z",
          model: "openai/gpt-5.4",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      },
    ];

    const aggregate = aggregateForecasts(races, "governors");
    expect(aggregate.races).toHaveLength(0);
    expect(aggregate.projected.Republican).toBe(8);
    expect(isRaceInForecastTab(races[0], "governors")).toBe(false);
  });

  it("groups seat distribution into buckets correctly", () => {
    const dist = {
      "54D-46R": 0.05,
      "53D-47R": 0.1,
      "52D-48R": 0.15,
      "51D-49R": 0.2,
      "50R-50D": 0.25,
      "51R-49D": 0.15,
      "52R-48D": 0.08,
      "53R-47D": 0.02,
    };
    const buckets = groupSeatDistribution(dist, "senate");
    expect(buckets).toHaveLength(5);

    // Strong D (53D+) should sum 54D and 53D: 0.05 + 0.10 = 0.15
    expect(buckets[0].label).toBe("Strong D (53D+)");
    expect(buckets[0].probability).toBe(0.15);

    // Narrow D (51-52D) should sum 52D and 51D: 0.15 + 0.20 = 0.35
    expect(buckets[1].label).toBe("Narrow D (51-52D)");
    expect(buckets[1].probability).toBe(0.35);

    // Tie (50-50): 0.25
    expect(buckets[2].label).toBe("Tie (50-50) or no majority");
    expect(buckets[2].probability).toBe(0.25);

    // Narrow R (51-52R) should sum 51R (49D) and 52R (48D): 0.15 + 0.08 = 0.23
    expect(buckets[3].label).toBe("Narrow R (51-52R)");
    expect(buckets[3].probability).toBe(0.23);

    // Strong R (53R+) should sum 53R (47D): 0.02
    expect(buckets[4].label).toBe("Strong R (53R+)");
    expect(buckets[4].probability).toBe(0.02);
  });

  it("uses House-specific distribution labels", () => {
    const buckets = groupSeatDistribution(
      {
        "218R-217D": 0.6,
        "223D-212R": 0.4,
      },
      "house",
    );

    expect(buckets[1].label).toBe("Narrow D (218-224D)");
    expect(buckets[1].probability).toBe(0.4);
    // 217D-218R is a Republican majority, not a tie.
    expect(buckets[3].label).toBe("Narrow R (218-224R)");
    expect(buckets[3].probability).toBe(0.6);
    expect(buckets[2].probability).toBe(0);
  });

  it("puts every House outcome in exactly one bucket, by who reaches 218", () => {
    const dist: Record<string, number> = {};
    for (let d = 205; d <= 230; d += 1) dist[`${d}D-${435 - d}R`] = 1 / 26;
    dist["216D-216R-3I"] = 0.01;
    const buckets = groupSeatDistribution(dist, "house");
    const byLabel = Object.fromEntries(
      buckets.map((b) => [b.label, b.outcomes.map((o) => o.key)]),
    );
    expect(byLabel["Narrow R (218-224R)"]).toContain("217D-218R");
    expect(byLabel["Narrow R (218-224R)"]).toContain("211D-224R");
    expect(byLabel["Strong R (225R+)"]).toContain("210D-225R");
    expect(byLabel["Narrow D (218-224D)"]).toContain("218D-217R");
    expect(byLabel["No majority (neither 218)"]).toEqual(["216D-216R-3I"]);
    const placed = buckets.reduce((n, b) => n + b.outcomes.length, 0);
    expect(placed).toBe(Object.keys(dist).length);
  });

  it("never drops a Senate or governors outcome that leaves both parties short", () => {
    const senate = groupSeatDistribution({ "49D-49R-2I": 1 }, "senate");
    expect(senate[2].probability).toBe(1);
    const governors = groupSeatDistribution({ "25D-24R-1I": 1 }, "governors");
    expect(governors[2].label).toBe("Even (neither party 26+)");
    expect(governors[2].probability).toBe(1);
  });

  it("builds a race href", () => {
    expect(raceHref("ga-senate-2026")).toBe("/races/ga-senate-2026/");
  });

  it("finds the most likely seat outcome, defaulting when empty", () => {
    expect(getMostLikelySeatOutcome({})).toEqual({ key: "", probability: 0 });
    expect(
      getMostLikelySeatOutcome({ "51D-49R": 0.3, "50D-50R": 0.45 }),
    ).toEqual({ key: "50D-50R", probability: 0.45 });
  });

  describe("resolveControlParty", () => {
    const aggregate = aggregateForecasts([], "senate");

    it("prefers the chamber summary's own control_party", () => {
      expect(
        resolveControlParty(
          "senate",
          { control_party: "Democratic" } as never,
          aggregate,
        ),
      ).toBe("Democratic");
    });

    it("resolves a Senate 50-50 projection via the data's VP tie-break party", () => {
      const tiedAggregate = {
        ...aggregate,
        projected: { Democratic: 50, Republican: 50, Other: 0 },
      };
      expect(
        resolveControlParty(
          "senate",
          { vp_tiebreak_party: "Democratic" } as never,
          tiedAggregate,
        ),
      ).toBe("Democratic");
      expect(
        resolveControlParty(
          "senate",
          { vp_tiebreak_party: "Republican" } as never,
          tiedAggregate,
        ),
      ).toBe("Republican");
    });

    it("leaves a Senate 50-50 undetermined when the tie-break party is unknown", () => {
      const tiedAggregate = {
        ...aggregate,
        projected: { Democratic: 50, Republican: 50, Other: 0 },
      };
      expect(resolveControlParty("senate", undefined, tiedAggregate)).toBe(
        "Other",
      );
    });

    it("falls back to whichever party meets the seat threshold", () => {
      const demAggregate = {
        ...aggregate,
        threshold: 51,
        projected: { Democratic: 52, Republican: 48, Other: 0 },
      };
      expect(resolveControlParty("senate", undefined, demAggregate)).toBe(
        "Democratic",
      );

      const noControlAggregate = {
        ...aggregate,
        threshold: 51,
        projected: { Democratic: 45, Republican: 45, Other: 10 },
      };
      expect(resolveControlParty("senate", undefined, noControlAggregate)).toBe(
        "Other",
      );
    });
  });

  describe("race sorting and filtering", () => {
    function race(
      id: string,
      overrides: Partial<ForecastRace["forecast"]> = {},
      raceOverrides: Partial<RaceSummary> = {},
    ): ForecastRace {
      return {
        ...baseRace,
        id,
        state: raceOverrides.state,
        title: raceOverrides.title ?? id,
        forecast: {
          party_probabilities: {},
          rating: "tossup",
          confidence: "medium",
          rationale: "test",
          based_on_poll_count: 1,
          generated_at: "2026-06-20T00:00:00Z",
          model: "test",
          source_urls: [],
          ...overrides,
        },
      } as ForecastRace;
    }

    it("scores races by named competitive-race relevance first, then rating closeness", () => {
      const named = race("ga-senate-2026", {}, { title: "Georgia Senate" });
      const other = race("wy-senate-2026", { rating: "tossup" });
      const chamberSummary = {
        competitive_races: ["Georgia Senate"],
      } as never;

      expect(getControlRelevanceScore(named, chamberSummary)).toBeLessThan(
        getControlRelevanceScore(other, chamberSummary),
      );
    });

    it("sorts by margin, probability and state", () => {
      const races = [
        race("a", { margin_estimate: 5 }),
        race("b", { margin_estimate: 1 }),
      ];
      const byMargin = sortForecastRaces(races, "margin", undefined);
      expect(byMargin.map((r) => r.id)).toEqual(["a", "b"]);

      const byState = sortForecastRaces(
        [
          race("a", {}, { state: "Wyoming" }),
          race("b", {}, { state: "Arizona" }),
        ],
        "state",
        undefined,
      );
      expect(byState.map((r) => r.id)).toEqual(["b", "a"]);
    });

    it("filters by selected state, rating bucket and party", () => {
      const races = [
        race(
          "a",
          { rating: "tossup", predicted_winner_party: "Democratic" },
          {
            state: "Nevada",
          },
        ),
        race(
          "b",
          { rating: "safe_r", predicted_winner_party: "Republican" },
          { state: "Alabama" },
        ),
      ];

      expect(
        filterForecastRaces(races, {
          selectedState: "Nevada",
          filterRating: "all",
          filterParty: "all",
        }).map((r) => r.id),
      ).toEqual(["a"]);

      expect(
        filterForecastRaces(races, {
          selectedState: null,
          filterRating: "likely_safe",
          filterParty: "all",
        }).map((r) => r.id),
      ).toEqual(["b"]);

      expect(
        filterForecastRaces(races, {
          selectedState: null,
          filterRating: "all",
          filterParty: "Republican",
        }).map((r) => r.id),
      ).toEqual(["b"]);
    });
  });

  describe("chamber classification generality", () => {
    // `office` is free text written by the research model, so the classifier
    // must not depend on one federal spelling — anchoring on a spelling used to
    // drop "US Senate" and bare "Senate" races off the forecast page entirely.
    it.each([
      "U.S. Senate",
      "US Senate",
      "United States Senate",
      "Senate",
      "Senator",
    ])("classifies %s as the federal Senate", (office) => {
      expect(officeGroup({ ...baseRace, id: "x-senate-2026", office })).toBe(
        "senate",
      );
    });

    it.each(["U.S. House", "US House of Representatives", "Congress"])(
      "classifies %s as the federal House",
      (office) => {
        expect(officeGroup({ ...baseRace, id: "x-house-2026", office })).toBe(
          "house",
        );
      },
    );

    it.each([
      "Georgia State Senate District 5",
      "State Senator",
      "State House of Representatives",
      "Virginia House of Delegates",
      "State Assembly",
      "General Assembly",
    ])("does not classify %s into any federal chamber", (office) => {
      expect(
        officeGroup({ ...baseRace, id: "x-state-2026", office }),
      ).toBeNull();
    });

    // Not Indiana-specific: the rule is "this state's governor is not up this
    // cycle", derived from GOVERNOR_HOLDOVERS.
    it.each(["Indiana", "Kentucky", "Louisiana", "Virginia"])(
      "excludes the %s governor race from governor control math",
      (state) => {
        const race = {
          ...baseRace,
          id: "xx-governor-2026",
          office: "Governor",
          state,
        } as RaceSummary;
        expect(isRaceInForecastTab(race, "governors")).toBe(false);
      },
    );

    it("still counts a governor race in a state that is on the ballot", () => {
      const race = {
        ...baseRace,
        id: "ga-governor-2026",
        office: "Governor",
        state: "Georgia",
      } as RaceSummary;
      expect(isRaceInForecastTab(race, "governors")).toBe(true);
    });

    it("resolves the holdover state from the race id when state is absent", () => {
      const race = {
        ...baseRace,
        id: "in-governor-2026",
        office: "Governor",
      } as RaceSummary;
      expect(isRaceInForecastTab(race, "governors")).toBe(false);
    });

    it("does not extend the governor holdover exclusion to other chambers", () => {
      const race = {
        ...baseRace,
        id: "in-house-01-2026",
        office: "U.S. House",
        state: "Indiana",
      } as RaceSummary;
      expect(isRaceInForecastTab(race, "house")).toBe(true);
    });
  });

  describe("fallbackPartyForRace", () => {
    // Mirrors `fallback_party_for_race` in shared/forecast_summary.py. The roster
    // steps must come first: they work for every race, where the per-state
    // INCUMBENT_FALLBACKS table only covers a handful of states.
    it("uses the roster's own incumbent before anything else", () => {
      const race = {
        ...baseRace,
        id: "oh-senate-2026",
        office: "U.S. Senate",
        state: "Ohio",
        candidates: [
          { name: "A", party: "Republican", incumbent: true },
          { name: "B", party: "Democratic", incumbent: false },
          { name: "C", party: "Democratic", incumbent: false },
        ],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "senate")).toBe("Republican");
    });

    it("falls back to the roster's party majority when nobody is flagged incumbent", () => {
      const race = {
        ...baseRace,
        id: "oh-senate-2026",
        office: "U.S. Senate",
        state: "Ohio",
        candidates: [
          { name: "A", party: "Democratic", incumbent: false },
          { name: "B", party: "Democratic", incumbent: false },
          { name: "C", party: "Republican", incumbent: false },
        ],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "senate")).toBe("Democratic");
    });

    it("prefers the roster over the hand-maintained state table", () => {
      // Vermont's governors entry is Republican; the roster says otherwise.
      const race = {
        ...baseRace,
        id: "vt-governor-2026",
        office: "Governor",
        state: "Vermont",
        candidates: [{ name: "A", party: "Democratic", incumbent: true }],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "governors")).toBe("Democratic");
    });

    it("uses the state table when the roster is empty", () => {
      const race = {
        ...baseRace,
        id: "vt-governor-2026",
        office: "Governor",
        state: "Vermont",
        candidates: [],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "governors")).toBe("Republican");
    });

    it("uses the Senate holdover table as the last resort", () => {
      const race = {
        ...baseRace,
        id: "wy-senate-2026",
        office: "U.S. Senate",
        state: "Wyoming",
        candidates: [],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "senate")).toBe("Republican");
    });

    it("returns null when nothing in the data supports a guess", () => {
      const race = {
        ...baseRace,
        id: "ga-house-05-2026",
        office: "U.S. House",
        state: "Georgia",
        candidates: [],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "house")).toBeNull();
    });

    it("does not guess from an evenly split roster", () => {
      const race = {
        ...baseRace,
        id: "ga-house-05-2026",
        office: "U.S. House",
        state: "Georgia",
        candidates: [
          { name: "A", party: "Democratic", incumbent: false },
          { name: "B", party: "Republican", incumbent: false },
        ],
      } as RaceSummary;
      expect(fallbackPartyForRace(race, "house")).toBeNull();
    });

    it("counts an unforecasted race toward the projection using the roster", () => {
      const races = [
        {
          ...baseRace,
          id: "ga-house-05-2026",
          office: "U.S. House",
          state: "Georgia",
          candidates: [{ name: "A", party: "Democratic", incumbent: true }],
        },
      ] as RaceSummary[];
      const aggregate = aggregateForecasts(races, "house");
      expect(aggregate.missingForecasts).toHaveLength(1);
      expect(aggregate.projected.Democratic).toBe(1);
    });
  });

  describe("electionCycleYear", () => {
    // Mirrors `election_cycle_year` in shared/forecast_summary.py. The page used
    // to hardcode "2026" into its headings, holdover copy and map tooltips —
    // user-facing sentences that go quietly wrong once the site covers another
    // cycle, with nothing to error on.
    it("reads the cycle off the race ids", () => {
      const races = [
        { ...baseRace, id: "ga-senate-2026" },
        { ...baseRace, id: "az-house-07-2026" },
        { ...baseRace, id: "me-governor-2026" },
      ] as RaceSummary[];
      expect(electionCycleYear(races)).toBe("2026");
    });

    it("falls back to election_date when an id carries no year", () => {
      const races = [
        { ...baseRace, id: "no-year-slug", election_date: "2028-11-07" },
      ] as RaceSummary[];
      expect(electionCycleYear(races)).toBe("2028");
    });

    it("is not swung by a single malformed id", () => {
      const races = [
        { ...baseRace, id: "ga-senate-2026" },
        { ...baseRace, id: "az-senate-2026" },
        { ...baseRace, id: "stray-2018" },
      ] as RaceSummary[];
      expect(electionCycleYear(races)).toBe("2026");
    });

    it("returns null when nothing carries a year", () => {
      const races = [
        { ...baseRace, id: "mystery", election_date: "" },
      ] as RaceSummary[];
      expect(electionCycleYear(races)).toBeNull();
    });

    it("agrees with the Python implementation on a mixed cycle", () => {
      const races = [
        { ...baseRace, id: "ga-senate-2028" },
        { ...baseRace, id: "az-house-07-2028" },
        { ...baseRace, id: "me-governor-2026" },
      ] as RaceSummary[];
      expect(electionCycleYear(races)).toBe("2028");
    });
  });

  describe("rating sort order", () => {
    const rated = (id: string, rating: ForecastRating) =>
      ({
        ...baseRace,
        id,
        office: "U.S. Senate",
        forecast: {
          predicted_winner_party: "Other",
          party_probabilities: {},
          rating,
          confidence: "low",
          rationale: "",
          based_on_poll_count: 0,
          generated_at: "2026-06-20T00:00:00Z",
          model: "m",
          source_urls: [],
          key_reasons: [],
          market_signals: [],
        },
      }) as ForecastRace;

    it("sorts an off-axis rating last, not ahead of Safe D", () => {
      // "other" is the rating a race gets when the forecast cannot place it on
      // the two-party spectrum — in practice, an independent in contention.
      // FORECAST_RATING_ORDER omits it, so indexOf returned -1 and those races
      // opened the list ahead of Safe D.
      const sorted = sortForecastRaces(
        [rated("a", "other"), rated("b", "safe_d"), rated("c", "tossup")],
        "rating",
        undefined,
      ).map((race) => race.id);
      expect(sorted).toEqual(["b", "c", "a"]);
    });

    it("gives every on-axis rating its documented position", () => {
      FORECAST_RATING_ORDER.forEach((rating, index) => {
        expect(ratingSortIndex(rating)).toBe(index);
      });
    });

    it("ranks an unrecognised rating past the end of the axis", () => {
      expect(ratingSortIndex("other")).toBe(FORECAST_RATING_ORDER.length);
    });

    it("still orders the full axis Safe D through Safe R", () => {
      const shuffled = [...FORECAST_RATING_ORDER]
        .reverse()
        .map((rating, i) => rated(`r${i}`, rating));
      const sorted = sortForecastRaces(shuffled, "rating", undefined).map(
        (race) => race.forecast.rating,
      );
      expect(sorted).toEqual(FORECAST_RATING_ORDER);
    });
  });
});

describe("isUncontestedForecastRace", () => {
  const base = {
    candidates: [
      { name: "A", party: "Democratic", incumbent: true },
      { name: "B", party: "Republican", incumbent: false },
    ],
  };
  it("flags the uncontested stage and single-candidate generals", async () => {
    const { isUncontestedForecastRace } = await import("./forecast");
    expect(
      isUncontestedForecastRace({ ...base, contest_stage: "uncontested" }),
    ).toBe(true);
    expect(
      isUncontestedForecastRace({
        candidates: [base.candidates[0]],
        contest_stage: "post_primary_general",
      }),
    ).toBe(true);
    expect(
      isUncontestedForecastRace({
        ...base,
        contest_stage: "post_primary_general",
      }),
    ).toBe(false);
  });
});

describe("summary forecasts without a rating", () => {
  it("formats a missing rating with a fallback label", () => {
    expect(formatRating("lean_d")).toBe("Lean D");
    expect(formatRating(null)).toBe("Not rated");
    expect(formatRating(undefined)).toBe("Not rated");
  });

  it("sorts a missing rating after every rated race", () => {
    expect(ratingSortIndex(null)).toBe(FORECAST_RATING_ORDER.length);
    expect(ratingCompetitiveness(undefined)).toBe(5);
  });
});

describe("same-party contests for chamber control", () => {
  function houseRace(
    id: string,
    forecast: Partial<ForecastRace["forecast"]>,
  ): ForecastRace {
    return {
      ...baseRace,
      id,
      title: id,
      office: "U.S. House",
      state: id.startsWith("ca-") ? "California" : "Pennsylvania",
      forecast: {
        party_probabilities: {},
        rating: "tossup",
        confidence: "medium",
        rationale: "test",
        based_on_poll_count: 1,
        generated_at: "2026-06-20T00:00:00Z",
        model: "test",
        source_urls: [],
        ...forecast,
      },
    } as ForecastRace;
  }

  // CA-07: Matsui vs Vang, both Democrats; a toss-up between candidates only.
  const ca07 = houseRace("ca-house-07-2026", {
    rating: "tossup",
    predicted_winner_party: "Democratic",
    win_probability: 0.54,
    party_probabilities: { Democratic: 1 },
  });
  const ca40 = houseRace("ca-house-40-2026", {
    rating: "tilt_r",
    predicted_winner_party: "Republican",
    win_probability: 0.56,
    party_probabilities: { Republican: 1 },
  });
  const pa07 = houseRace("pa-house-07-2026", {
    rating: "tossup",
    predicted_winner_party: "Republican",
    win_probability: 0.52,
    party_probabilities: { Democratic: 0.48, Republican: 0.52 },
  });

  it("detects a same-party contest and rates it safe for control", () => {
    expect(samePartyContestParty(ca07.forecast.party_probabilities)).toBe(
      "Democratic",
    );
    expect(controlRating(ca07.forecast)).toBe("safe_d");
    expect(controlRating(ca40.forecast)).toBe("safe_r");
    expect(controlRating(pa07.forecast)).toBe("tossup");
  });

  it("counts same-party contests as safe seats in the ratings tally", () => {
    const aggregate = aggregateForecasts([ca07, ca40, pa07], "house");
    expect(aggregate.ratingCounts.tossup).toBe(1);
    expect(aggregate.ratingCounts.tilt_r).toBe(0);
    expect(aggregate.ratingCounts.safe_d).toBe(1);
    expect(aggregate.ratingCounts.safe_r).toBe(1);
    expect(aggregate.projected).toMatchObject({ Democratic: 1, Republican: 2 });
  });

  it("gives same-party contests the lowest control relevance", () => {
    const safe = houseRace("tx-house-01-2026", {
      rating: "safe_r",
      win_probability: 0.99,
      party_probabilities: { Democratic: 0.01, Republican: 0.99 },
    });
    const summary = { competitive_races: ["ca-house-07-2026"] };
    expect(getControlRelevanceScore(ca07, summary as never)).toBeGreaterThan(
      getControlRelevanceScore(safe, summary as never),
    );
    expect(
      sortForecastRaces([ca07, safe, pa07], "control_relevance", undefined).map(
        (race) => race.id,
      ),
    ).toEqual(["pa-house-07-2026", "tx-house-01-2026", "ca-house-07-2026"]);
  });

  it("keeps same-party contests out of the toss-up filter", () => {
    const options = { selectedState: null, filterParty: "all" };
    expect(
      filterForecastRaces([ca07, ca40, pa07], {
        ...options,
        filterRating: "tossup",
      }).map((race) => race.id),
    ).toEqual(["pa-house-07-2026"]);
    expect(
      filterForecastRaces([ca07, ca40, pa07], {
        ...options,
        filterRating: "likely_safe",
      }).map((race) => race.id),
    ).toEqual(["ca-house-07-2026", "ca-house-40-2026"]);
  });
});

describe("ratingCompetitiveness", () => {
  // Lower is more competitive; the ordering drives "closest race" selection.
  it("orders ratings from tossup outward", () => {
    const order = [
      "tossup",
      "tilt_d",
      "lean_r",
      "likely_d",
      "safe_r",
    ] as ForecastRating[];
    const scores = order.map(ratingCompetitiveness);

    expect(scores).toEqual([0, 1, 2, 3, 4]);
    expect([...scores].sort((a, b) => a - b)).toEqual(scores);
  });

  it("scores an unknown rating as least competitive", () => {
    expect(ratingCompetitiveness("other" as ForecastRating)).toBe(5);
  });

  it("scores both parties of a band identically", () => {
    expect(ratingCompetitiveness("lean_d" as ForecastRating)).toBe(
      ratingCompetitiveness("lean_r" as ForecastRating),
    );
  });
});
