export const GOVERNOR_HOLDOVERS: Record<string, "Democratic" | "Republican"> = {
  Delaware: "Democratic",
  Kentucky: "Democratic",
  "North Carolina": "Democratic",
  "New Jersey": "Democratic",
  Washington: "Democratic",
  Virginia: "Democratic",
  Indiana: "Republican",
  Louisiana: "Republican",
  Mississippi: "Republican",
  Missouri: "Republican",
  Montana: "Republican",
  "North Dakota": "Republican",
  Utah: "Republican",
  "West Virginia": "Republican",
};

export const SENATE_HOLDOVERS: Record<string, ("Democratic" | "Republican")[]> =
  {
    // 15 States with no Senate races in 2026 (2 holdover seats each)
    Arizona: ["Democratic", "Democratic"],
    California: ["Democratic", "Democratic"],
    Connecticut: ["Democratic", "Democratic"],
    Hawaii: ["Democratic", "Democratic"],
    Indiana: ["Republican", "Republican"],
    Maryland: ["Democratic", "Democratic"],
    Missouri: ["Republican", "Republican"],
    Nevada: ["Democratic", "Democratic"],
    "New York": ["Democratic", "Democratic"],
    "North Dakota": ["Republican", "Republican"],
    Pennsylvania: ["Democratic", "Republican"],
    Utah: ["Republican", "Republican"],
    Vermont: ["Democratic", "Democratic"],
    Washington: ["Democratic", "Democratic"],
    Wisconsin: ["Democratic", "Republican"],

    // 2 States where both senators share the same party; race is in 2026 but listed here
    // so the non-contested holdover seat is counted when the race is active (1 seat counted),
    // or both seats are counted if no forecast exists (2 seats counted as baseline fallback).
    Virginia: ["Democratic", "Democratic"],
    "West Virginia": ["Republican", "Republican"],

    // 33 States with forecasted Senate races in 2026 (1 holdover seat each)
    Colorado: ["Democratic"],
    Delaware: ["Democratic"],
    Georgia: ["Democratic"],
    Illinois: ["Democratic"],
    Maine: ["Democratic"],
    Massachusetts: ["Democratic"],
    Michigan: ["Democratic"],
    Minnesota: ["Democratic"],
    "New Hampshire": ["Democratic"],
    "New Jersey": ["Democratic"],
    "New Mexico": ["Democratic"],
    Oregon: ["Democratic"],
    "Rhode Island": ["Democratic"],

    Alabama: ["Republican"],
    Alaska: ["Republican"],
    Arkansas: ["Republican"],
    Florida: ["Republican"],
    Idaho: ["Republican"],
    Iowa: ["Republican"],
    Kansas: ["Republican"],
    Kentucky: ["Republican"],
    Louisiana: ["Republican"],
    Mississippi: ["Republican"],
    Montana: ["Republican"],
    Nebraska: ["Republican"],
    "North Carolina": ["Republican"],
    Ohio: ["Republican"],
    Oklahoma: ["Republican"],
    "South Carolina": ["Republican"],
    "South Dakota": ["Republican"],
    Tennessee: ["Republican"],
    Texas: ["Republican"],
    Wyoming: ["Republican"],
  };

/**
 * Each chamber's composition going into this election: the baseline for "net
 * change". Update it together with the holdover tables above.
 */
export const CURRENT_CHAMBER_COMPOSITION: Record<
  "house" | "senate" | "governors",
  Record<"Democratic" | "Republican" | "Other", number>
> = {
  house: { Democratic: 212, Republican: 218, Other: 1 },
  senate: { Democratic: 47, Republican: 53, Other: 0 },
  governors: { Democratic: 24, Republican: 26, Other: 0 },
};

/** Total seats in each chamber. */
export const CHAMBER_SEAT_TOTALS: Record<
  "house" | "senate" | "governors",
  number
> = {
  house: 435,
  senate: 100,
  governors: 50,
};

/** Seats (or governorships) that make a majority in each chamber. */
export const CHAMBER_MAJORITY: Record<
  "house" | "senate" | "governors",
  number
> = {
  house: 218,
  senate: 51,
  governors: 26,
};

export interface Holdover {
  state: string;
  party: "Democratic" | "Republican" | "Other";
  count: number;
}

/**
 * Seats not on this cycle's ballot. The House has none; a state with a Senate
 * race on the ballot (`activeStates`) keeps only its first listed seat.
 */
export function chamberHoldovers(
  chamber: "house" | "senate" | "governors",
  activeStates: ReadonlySet<string | null>,
): Holdover[] {
  if (chamber === "house") return [];
  if (chamber === "governors")
    return Object.entries(GOVERNOR_HOLDOVERS).map(([state, party]) => ({
      state,
      party,
      count: 1,
    }));
  return Object.entries(SENATE_HOLDOVERS).flatMap(([state, parties]) => {
    const seats = activeStates.has(state) ? parties.slice(0, 1) : parties;
    return [...new Set(seats)].map((party) => ({
      state,
      party,
      count: seats.filter((seat) => seat === party).length,
    }));
  });
}

/** Seats held by nobody: composition plus vacancies must equal the chamber total. */
export const CHAMBER_VACANCIES: Record<
  "house" | "senate" | "governors",
  number
> = {
  house: 4,
  senate: 0,
  governors: 0,
};
