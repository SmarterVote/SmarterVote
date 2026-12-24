import type {
  ChamberForecastDetails,
  ForecastRating,
  RaceSummary,
} from "$lib/types";
import {
  CHAMBER_SEAT_TOTALS,
  CURRENT_CHAMBER_COMPOSITION,
  CHAMBER_MAJORITY,
  chamberHoldovers,
  GOVERNOR_HOLDOVERS,
  SENATE_HOLDOVERS,
  type Holdover,
} from "./holdovers";
import { classifyOffice } from "./office";
import { canonicalRaceState } from "./states";
import { isUncontestedRace } from "$lib/utils/racePage";

/** Show "Uncontested" instead of a rating or odds; the race still counts in seat totals. */
export function isUncontestedForecastRace(
  race: Pick<RaceSummary, "contest_stage" | "candidates">,
): boolean {
  const active = (race.candidates ?? []).filter(
    (candidate) => !(candidate as { withdrawn?: boolean }).withdrawn,
  ).length;
  return isUncontestedRace(race, active);
}

export type ForecastTab = "house" | "senate" | "governors";

export const FORECAST_TABS: ForecastTab[] = ["house", "senate", "governors"];

export interface ForecastRace extends RaceSummary {
  forecast: NonNullable<RaceSummary["forecast"]>;
}

/** Partisan rating display order used for the ratings breakdown grid and race sorting (excludes "other"). */
export const FORECAST_RATING_ORDER: ForecastRating[] = [
  "safe_d",
  "likely_d",
  "lean_d",
  "tilt_d",
  "tossup",
  "tilt_r",
  "lean_r",
  "likely_r",
  "safe_r",
];

export interface ForecastAggregate {
  tab: ForecastTab;
  label: string;
  threshold: number;
  projected: Record<string, number>;
  baseline: Record<string, number>;
  netChange: Record<string, number>;
  ratingCounts: Record<ForecastRating, number>;
  races: ForecastRace[];
  missingForecasts: RaceSummary[];
  totalExpected: number;
  /** Forecasted races whose favored party is unknown (not in `projected`). */
  uncountedForecasts?: number;
  /**
   * Every seat left out of `projected` because neither a forecast nor any
   * holder evidence names a party — forecasted or not. Matches
   * `uncounted_seats` in shared/forecast_summary.py.
   */
  uncountedSeats?: number;
  holdovers: Holdover[];
}

const RATINGS: ForecastRating[] = [...FORECAST_RATING_ORDER, "other"];

const DISTRICT_OF_COLUMBIA = "District of Columbia";

/**
 * Canonical full state name for a race, or null for DC, which has no voting
 * seat and no governor. Must match `race_state` in shared/forecast_summary.py.
 */
export function getRaceState(race: RaceSummary): string | null {
  const state = canonicalRaceState(race);
  return state === DISTRICT_OF_COLUMBIA ? null : state;
}

/**
 * Last-resort party guess for a race with no usable roster. Must match
 * INCUMBENT_FALLBACKS in shared/forecast_summary.py.
 */
export const INCUMBENT_FALLBACKS: Record<
  string,
  Record<string, "Democratic" | "Republican">
> = {
  governors: {
    Illinois: "Democratic",
    "New York": "Democratic",
    Vermont: "Republican",
    Wisconsin: "Democratic",
  },
  senate: {
    Virginia: "Democratic",
    "West Virginia": "Republican",
  },
  house: {},
};

/** The forecast tab a race counts toward; null for state and local offices. */
export function officeGroup(race: RaceSummary): ForecastTab | null {
  const kind = classifyOffice(race.office);
  if (kind === "senate" || kind === "house") return kind;
  // Python's office_group counts every "governor" spelling, so match it here.
  if (kind === "governor" || kind === "lieutenant_governor") return "governors";
  return null;
}

export type ForecastParty = "Democratic" | "Republican" | "Other";

const UNKNOWN_PARTY_LABELS = new Set([
  "",
  "unknown",
  "none",
  "n/a",
  "na",
  "null",
  "tbd",
  "undecided",
  "tossup",
  "toss-up",
  // A bare "Other" winner label is the pipeline's "unspecified" placeholder;
  // resolve it from the probabilities like shared/forecast_summary.py does.
  "other",
]);

const DEMOCRATIC_PARTY_LABELS = new Set(["d", "dem", "dfl"]);
const REPUBLICAN_PARTY_LABELS = new Set(["r", "rep", "gop"]);

/**
 * Democratic, Republican, or "Other" for a known non-major party; null for an
 * empty or unknown label. Must match `classify_party` in
 * shared/forecast_summary.py.
 */
export function partyFromLabel(label?: string | null): ForecastParty | null {
  const value = (label || "").trim().toLowerCase();
  if (UNKNOWN_PARTY_LABELS.has(value)) return null;
  if (DEMOCRATIC_PARTY_LABELS.has(value) || value.includes("democrat"))
    return "Democratic";
  if (REPUBLICAN_PARTY_LABELS.has(value) || value.includes("republican"))
    return "Republican";
  return "Other";
}

/** Probability per party, likeliest first. Parties with no positive share are left out. */
function partyProbabilities(
  probs?: Record<string, number> | null,
): [ForecastParty, number][] {
  const totals = new Map<ForecastParty, number>();
  for (const [key, raw] of Object.entries(probs ?? {})) {
    const prob = Number(raw);
    const party =
      key.trim().toLowerCase() === "other" ? "Other" : partyFromLabel(key);
    if (party && Number.isFinite(prob))
      totals.set(party, (totals.get(party) ?? 0) + prob);
  }
  return [...totals].filter(([, prob]) => prob > 0).sort((a, b) => b[1] - a[1]);
}

/**
 * The party a forecast favors, or null when it does not say. A favored
 * independent is "Other", never folded into a major party, and the incumbent's
 * party is never used as a guess.
 */
export function forecastWinnerParty(
  party?: string | null,
  probs?: Record<string, number> | null,
): ForecastParty | null {
  const fromParty = partyFromLabel(party);
  if (fromParty) return fromParty;

  const [best, runnerUp] = partyProbabilities(probs);
  return best && best[1] !== runnerUp?.[1] ? best[0] : null;
}

const SAME_PARTY_PROBABILITY = 0.999;

/**
 * The major party certain to hold the seat, or null: a top-two general between
 * co-partisans is rated on its candidates, but party control is settled. Must
 * match `same_party_contest_party` in shared/forecast_summary.py.
 */
export function samePartyContestParty(
  probs?: Record<string, number> | null,
): "Democratic" | "Republican" | null {
  const ranked = partyProbabilities(probs);
  const total = ranked.reduce((sum, [, prob]) => sum + prob, 0);
  if (!total || ranked[0][1] / total < SAME_PARTY_PROBABILITY) return null;
  const party = ranked[0][0];
  return party === "Other" ? null : party;
}

/**
 * The rating for party-control purposes (chamber tallies, competitive lists,
 * map fills): a same-party contest is safe for its party. A race's own page
 * keeps the candidate-level rating.
 */
export function controlRating(
  forecast:
    | {
        rating?: ForecastRating | null;
        party_probabilities?: Record<string, number> | null;
      }
    | null
    | undefined,
): ForecastRating | null {
  if (!forecast) return null;
  const party = samePartyContestParty(forecast.party_probabilities);
  if (party === "Democratic") return "safe_d";
  if (party === "Republican") return "safe_r";
  return forecast.rating ?? null;
}

/** {@link forecastWinnerParty} for display code that needs a bucket: unknown is "Other". */
export function normalizeForecastParty(
  party?: string | null,
  probs?: Record<string, number> | null,
): ForecastParty {
  return forecastWinnerParty(party, probs) ?? "Other";
}

/** 0 for a toss-up up to 4 for a safe seat; 5 when there is no usable rating. */
export function ratingCompetitiveness(
  rating: ForecastRating | null | undefined,
): number {
  const strengths = ["tossup", "tilt", "lean", "likely", "safe"];
  const index = strengths.indexOf((rating ?? "").split("_")[0]);
  return index === -1 ? strengths.length : index;
}

function emptyRatingCounts(): Record<ForecastRating, number> {
  return Object.fromEntries(RATINGS.map((rating) => [rating, 0])) as Record<
    ForecastRating,
    number
  >;
}

/**
 * False in a holdover state, whose governorship GOVERNOR_HOLDOVERS already
 * counts. Must match `is_chamber_control_race` in shared/forecast_summary.py.
 */
export function isValidGovernorControlRace(race: RaceSummary): boolean {
  const state = getRaceState(race);
  return !state || !(state in GOVERNOR_HOLDOVERS);
}

/**
 * Best guess at who holds a race with no forecast, or null when nothing
 * supports one. The order must match `fallback_party_for_race` in
 * shared/forecast_summary.py.
 */
export function fallbackPartyForRace(
  race: RaceSummary,
  tab: ForecastTab,
): ForecastParty | null {
  const candidates = race.candidates ?? [];

  const incumbent = candidates.find((candidate) => candidate.incumbent);
  if (incumbent) {
    const party = partyFromLabel(incumbent.party);
    if (party) return party;
  }

  if (candidates.length > 0) {
    let democratic = 0;
    let republican = 0;
    for (const candidate of candidates) {
      const party = partyFromLabel(candidate.party);
      if (party === "Democratic") democratic += 1;
      else if (party === "Republican") republican += 1;
    }
    if (democratic > republican) return "Democratic";
    if (republican > democratic) return "Republican";
  }

  const state = getRaceState(race);
  if (!state) return null;

  const stateFallback = INCUMBENT_FALLBACKS[tab]?.[state];
  if (stateFallback) return stateFallback;

  if (tab === "senate") {
    const seats = SENATE_HOLDOVERS[state];
    if (seats && seats.length > 0) return seats[seats.length - 1];
  }

  return null;
}

const RACE_ID_YEAR = /-(\d{4})$/;

/**
 * The most common election year among these races, or null if none say. Must
 * match `election_cycle_year` in shared/forecast_summary.py.
 */
export function electionCycleYear(races: RaceSummary[]): string | null {
  const counts = new Map<string, number>();
  for (const race of races) {
    const fromId = RACE_ID_YEAR.exec(race.id || "");
    let year = fromId ? fromId[1] : null;
    if (!year && typeof race.election_date === "string") {
      const candidate = race.election_date.slice(0, 4);
      if (/^\d{4}$/.test(candidate)) year = candidate;
    }
    if (year) counts.set(year, (counts.get(year) ?? 0) + 1);
  }
  let best: string | null = null;
  let bestCount = 0;
  for (const [year, count] of counts) {
    if (count > bestCount) {
      best = year;
      bestCount = count;
    }
  }
  return best;
}

/** Position of a rating on the Safe D → Safe R axis; "other" and unrated sort last. */
export function ratingSortIndex(
  rating: ForecastRating | null | undefined,
): number {
  if (!rating) return FORECAST_RATING_ORDER.length;
  const index = FORECAST_RATING_ORDER.indexOf(rating);
  return index === -1 ? FORECAST_RATING_ORDER.length : index;
}

export function isForecastTab(
  value: string | null | undefined,
): value is ForecastTab {
  return !!value && (FORECAST_TABS as string[]).includes(value);
}

/** Spellings people type for a tab ("?tab=governor"), mapped to the real id. */
const FORECAST_TAB_ALIASES: Record<string, ForecastTab> = {
  governor: "governors",
  gov: "governors",
  govs: "governors",
  gubernatorial: "governors",
  senates: "senate",
  houses: "house",
};

export function parseForecastTab(
  value: string | null | undefined,
): ForecastTab {
  const key = (value ?? "").trim().toLowerCase();
  if (isForecastTab(key)) return key;
  return FORECAST_TAB_ALIASES[key] ?? "house";
}

export function isRaceInForecastTab(
  race: RaceSummary,
  tab: ForecastTab,
): boolean {
  if (officeGroup(race) !== tab) return false;
  if (tab === "governors" && !isValidGovernorControlRace(race)) return false;
  return true;
}

export function aggregateForecasts(
  races: RaceSummary[],
  tab: ForecastTab,
): ForecastAggregate {
  const label =
    tab === "house" ? "House" : tab === "senate" ? "Senate" : "Governors";

  const projected: Record<string, number> = {
    Democratic: 0,
    Republican: 0,
    Other: 0,
  };
  const current = { ...CURRENT_CHAMBER_COMPOSITION[tab] };
  const ratingCounts = emptyRatingCounts();

  const scoped = races.filter((race) => isRaceInForecastTab(race, tab));

  const activeStates = new Set(
    scoped.map(getRaceState).filter(Boolean) as string[],
  );

  const holdovers = chamberHoldovers(tab, activeStates);
  for (const { party, count } of holdovers) projected[party] += count;

  const forecasted: ForecastRace[] = [];
  const missingForecasts: RaceSummary[] = [];
  let uncountedForecasts = 0;
  let uncountedSeats = 0;

  for (const race of scoped) {
    if (!race.forecast) {
      missingForecasts.push(race);
      const fallbackParty = fallbackPartyForRace(race, tab);
      if (fallbackParty) {
        projected[fallbackParty] = (projected[fallbackParty] ?? 0) + 1;
      } else {
        uncountedSeats += 1;
      }
      continue;
    }
    forecasted.push(race as ForecastRace);
    const party = forecastWinnerParty(
      race.forecast.predicted_winner_party,
      race.forecast.party_probabilities,
    );
    // A forecast naming no party counts for the seat's current holder, as in
    // shared/forecast_summary.py.
    const seatParty = party ?? fallbackPartyForRace(race, tab);
    if (seatParty) projected[seatParty] = (projected[seatParty] ?? 0) + 1;
    else {
      uncountedForecasts += 1;
      uncountedSeats += 1;
    }
    // A same-party contest counts as safe: control of the seat is certain.
    const rating = controlRating(race.forecast);
    if (rating) ratingCounts[rating] = (ratingCounts[rating] ?? 0) + 1;
  }

  forecasted.sort((a, b) => {
    const ratingDelta =
      ratingCompetitiveness(controlRating(a.forecast)) -
      ratingCompetitiveness(controlRating(b.forecast));
    if (ratingDelta !== 0) return ratingDelta;
    return (
      (a.forecast.win_probability ?? 1) - (b.forecast.win_probability ?? 1)
    );
  });

  return {
    tab,
    label,
    threshold: CHAMBER_MAJORITY[tab],
    projected,
    baseline: current,
    netChange: {
      Democratic: (projected.Democratic ?? 0) - (current.Democratic ?? 0),
      Republican: (projected.Republican ?? 0) - (current.Republican ?? 0),
      Other: (projected.Other ?? 0) - (current.Other ?? 0),
    },
    ratingCounts,
    races: forecasted,
    missingForecasts,
    totalExpected: CHAMBER_SEAT_TOTALS[tab],
    holdovers,
    uncountedForecasts,
    uncountedSeats,
  };
}

/** Display label; a summary forecast may arrive without a rating. */
export function formatRating(
  rating: ForecastRating | null | undefined,
): string {
  if (!rating) return "Not rated";
  const labels: Record<ForecastRating, string> = {
    safe_d: "Safe D",
    likely_d: "Likely D",
    lean_d: "Lean D",
    tilt_d: "Tilt D",
    tossup: "Toss-up",
    tilt_r: "Tilt R",
    lean_r: "Lean R",
    likely_r: "Likely R",
    safe_r: "Safe R",
    other: "Other",
  };
  return labels[rating] ?? "Not rated";
}

export function formatNet(value: number): string {
  if (value > 0) return `+${value}`;
  return String(value);
}

export interface SeatOutcome {
  key: string;
  probability: number;
  dSeats: number;
  rSeats: number;
}

export interface GroupedSeatBucket {
  label: string;
  probability: number;
  colorClass: string;
  /** Text colour for a label drawn on `colorClass`; each pair is ≥ 4.5:1. */
  textClass: string;
  outcomes: SeatOutcome[];
}

export function parseSeatDistributionKey(key: string): {
  dSeats: number;
  rSeats: number;
} {
  const matchD = key.match(/(\d+)D/);
  const matchR = key.match(/(\d+)R/);
  const dSeats = matchD ? parseInt(matchD[1], 10) : 50;
  const rSeats = matchR ? parseInt(matchR[1], 10) : 50;
  return { dSeats, rSeats };
}

/** Where a "strong" majority starts, and what falling short of one is called. */
const SEAT_BUCKETS: Record<ForecastTab, { strong: number; middle: string }> = {
  senate: { strong: 53, middle: "Tie (50-50) or no majority" },
  governors: { strong: 28, middle: "Even (neither party 26+)" },
  house: { strong: 225, middle: "No majority (neither 218)" },
};

export function groupSeatDistribution(
  dist: Record<string, number>,
  tab: ForecastTab = "senate",
): GroupedSeatBucket[] {
  if (!dist) return [];

  const outcomes: SeatOutcome[] = Object.entries(dist).map(
    ([key, probability]) => {
      const { dSeats, rSeats } = parseSeatDistributionKey(key);
      return { key, probability, dSeats, rSeats };
    },
  );

  outcomes.sort((a, b) => b.dSeats - a.dSeats);

  const majority = CHAMBER_MAJORITY[tab];
  const { strong, middle } = SEAT_BUCKETS[tab];
  const bucket = (
    label: string,
    colorClass: string,
    textClass: string,
  ): GroupedSeatBucket => ({
    label,
    probability: 0,
    colorClass,
    textClass,
    outcomes: [],
  });
  // White needs the deep fills to clear WCAG AA; the lighter ones take dark ink.
  const buckets = [
    bucket(
      `Strong D (${strong}D+)`,
      "bg-blue-600 dark:bg-blue-700",
      "text-white",
    ),
    bucket(
      `Narrow D (${majority}-${strong - 1}D)`,
      "bg-blue-400",
      "text-blue-950",
    ),
    bucket(middle, "bg-slate-400", "text-slate-950"),
    bucket(
      `Narrow R (${majority}-${strong - 1}R)`,
      "bg-red-400",
      "text-red-950",
    ),
    bucket(
      `Strong R (${strong}R+)`,
      "bg-red-600 dark:bg-red-700",
      "text-white",
    ),
  ];
  const bucketIndex = ({ dSeats, rSeats }: SeatOutcome) => {
    if (dSeats >= majority) return dSeats >= strong ? 0 : 1;
    if (rSeats >= majority) return rSeats >= strong ? 4 : 3;
    return 2;
  };

  for (const outcome of outcomes) {
    const target = buckets[bucketIndex(outcome)];
    target.probability += outcome.probability;
    target.outcomes.push(outcome);
  }

  buckets.forEach((b) => {
    b.probability = Math.round(b.probability * 10000) / 10000;
  });

  return buckets;
}

export function raceHref(id: string): string {
  return `/races/${id}/`;
}

/** Most likely single outcome (e.g. "51D - 49R") from a seat distribution. */
export function getMostLikelySeatOutcome(dist: Record<string, number> = {}): {
  key: string;
  probability: number;
} {
  let best = { key: "", probability: 0 };
  for (const [key, prob] of Object.entries(dist)) {
    if (prob > best.probability) best = { key, probability: prob };
  }
  return best;
}

/**
 * The projected controlling party: the chamber summary's own answer, else the
 * seat projection. A 50-50 Senate is undetermined ("Other") unless the summary
 * names the Vice President's party.
 */
export function resolveControlParty(
  tab: ForecastTab,
  chamberSummary: ChamberForecastDetails | undefined,
  aggregate: ForecastAggregate,
): ForecastParty {
  if (chamberSummary?.control_party) return chamberSummary.control_party;

  if (
    tab === "senate" &&
    (aggregate.projected.Democratic ?? 0) === 50 &&
    (aggregate.projected.Republican ?? 0) === 50
  ) {
    const tiebreak = partyFromLabel(chamberSummary?.vp_tiebreak_party);
    return tiebreak === "Democratic" || tiebreak === "Republican"
      ? tiebreak
      : "Other";
  }
  if ((aggregate.projected.Democratic ?? 0) >= aggregate.threshold) {
    return "Democratic";
  }
  if ((aggregate.projected.Republican ?? 0) >= aggregate.threshold) {
    return "Republican";
  }
  return "Other";
}

/** Lower scores matter more for chamber control: the summary's named races first, then the closest. */
export function getControlRelevanceScore(
  race: RaceSummary,
  chamberSummary: ChamberForecastDetails | undefined,
): number {
  // Party control of a same-party contest is certain: it can never move the
  // chamber, whatever its candidate-level rating says.
  if (samePartyContestParty(race.forecast?.party_probabilities)) return 2000;

  const title = race.title || "";
  const id = race.id || "";
  const isKey = chamberSummary?.competitive_races?.some(
    (t) => t === title || title.includes(t) || id.includes(t),
  );

  let ratingPriority = 4;
  if (race.forecast) {
    const r = (race.forecast.rating ?? "").toLowerCase();
    if (r.includes("tossup") || r.includes("toss-up")) {
      ratingPriority = 0;
    } else if (r.includes("tilt")) {
      ratingPriority = 1;
    } else if (r.includes("lean")) {
      ratingPriority = 2;
    } else if (r.includes("likely")) {
      ratingPriority = 3;
    } else if (r.includes("safe")) {
      ratingPriority = 4;
    }
  }

  const winProb = race.forecast?.win_probability ?? 0.5;
  const closeness = Math.abs(winProb - 0.5);

  const keyWeight = isKey ? 0 : 1000;
  const ratingWeight = ratingPriority * 100;
  const closenessWeight = closeness * 10;

  return keyWeight + ratingWeight + closenessWeight;
}

export type ForecastRaceSortBy =
  | "control_relevance"
  | "competitiveness"
  | "dem_pickup"
  | "gop_pickup"
  | "probability"
  | "margin"
  | "state"
  | "rating";

/** Pure sort of forecasted races per the "Sort by" dropdown on the forecast page. */
export function sortForecastRaces(
  races: ForecastRace[],
  sortBy: ForecastRaceSortBy | string,
  chamberSummary: ChamberForecastDetails | undefined,
): ForecastRace[] {
  const sorted = [...races];
  sorted.sort((a, b) => {
    if (sortBy === "state") {
      const stateA = getRaceState(a) || "";
      const stateB = getRaceState(b) || "";
      return stateA.localeCompare(stateB);
    }
    if (sortBy === "rating") {
      return (
        ratingSortIndex(a.forecast.rating) - ratingSortIndex(b.forecast.rating)
      );
    }
    if (sortBy === "probability") {
      const probA = a.forecast.win_probability ?? 0;
      const probB = b.forecast.win_probability ?? 0;
      return probB - probA;
    }
    if (sortBy === "margin") {
      const marginA = Math.abs(a.forecast.margin_estimate ?? 0);
      const marginB = Math.abs(b.forecast.margin_estimate ?? 0);
      return marginB - marginA;
    }
    if (sortBy === "dem_pickup") {
      const demProbA = a.forecast.party_probabilities?.Democratic ?? 0;
      const demProbB = b.forecast.party_probabilities?.Democratic ?? 0;
      return demProbB - demProbA;
    }
    if (sortBy === "gop_pickup") {
      const gopProbA = a.forecast.party_probabilities?.Republican ?? 0;
      const gopProbB = b.forecast.party_probabilities?.Republican ?? 0;
      return gopProbB - gopProbA;
    }
    if (sortBy === "competitiveness") {
      const diffA = Math.abs((a.forecast.win_probability ?? 0.5) - 0.5);
      const diffB = Math.abs((b.forecast.win_probability ?? 0.5) - 0.5);
      return diffA - diffB;
    }
    return (
      getControlRelevanceScore(a, chamberSummary) -
      getControlRelevanceScore(b, chamberSummary)
    );
  });
  return sorted;
}

export interface ForecastRaceFilterOptions {
  selectedState: string | null;
  filterRating: string;
  filterParty: string;
}

/** Pure filter of forecasted races per the state map selection and filter pills. */
export function filterForecastRaces(
  races: ForecastRace[],
  { selectedState, filterRating, filterParty }: ForecastRaceFilterOptions,
): ForecastRace[] {
  return races.filter((race) => {
    if (selectedState && getRaceState(race) !== selectedState) return false;

    if (filterRating !== "all") {
      // Filters match the ratings breakdown tiles, which count control ratings.
      const rating = (controlRating(race.forecast) ?? "").toLowerCase();
      if (filterRating === "tossup" && !rating.includes("tossup")) return false;
      if (filterRating === "tilt" && !rating.startsWith("tilt_")) return false;
      if (filterRating === "lean" && !rating.startsWith("lean_")) return false;
      if (
        filterRating === "likely_safe" &&
        !rating.startsWith("likely_") &&
        !rating.startsWith("safe_")
      )
        return false;
    }
    if (filterParty !== "all") {
      const party = normalizeForecastParty(
        race.forecast.predicted_winner_party,
        race.forecast.party_probabilities,
      );
      if (filterParty !== party) return false;
    }

    return true;
  });
}
