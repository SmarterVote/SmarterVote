import type { OfficialOffice } from "./types";
import { STATE_NAMES_BY_CODE } from "$lib/utils/states";

/** Everything needed to name an office; an Official and an OfficialTerm both fit. */
export interface OfficeSeat {
  office: OfficialOffice;
  state: string | null;
  district: number | null;
}

/** Territories with a House delegate; `$lib/utils/states` covers states and DC. */
const TERRITORY_NAMES: Readonly<Record<string, string>> = {
  as: "American Samoa",
  gu: "Guam",
  mp: "Northern Mariana Islands",
  pr: "Puerto Rico",
  vi: "U.S. Virgin Islands",
};

/** Places that take "the" in running text. */
const TAKES_ARTICLE = new Set(["dc", "mp", "vi"]);

/** House seats held by a delegate or the resident commissioner. */
const NON_VOTING_STATES = new Set(["dc", ...Object.keys(TERRITORY_NAMES)]);

/** "Georgia" for "GA", "Guam" for "GU"; null for national offices. */
export function officialStateName(code: string | null): string | null {
  if (!code) return null;
  const key = code.toLowerCase();
  return STATE_NAMES_BY_CODE[key] ?? TERRITORY_NAMES[key] ?? code;
}

/** Every state and territory code this module can name, as code/name pairs. */
export function allStateNames(): Array<{ code: string; name: string }> {
  return Object.entries({ ...STATE_NAMES_BY_CODE, ...TERRITORY_NAMES }).map(
    ([code, name]) => ({ code: code.toUpperCase(), name }),
  );
}

/** The code for a state's name or code, in any case. */
export function stateCodeOf(state: string): string | null {
  const wanted = state.trim().toLowerCase();
  return (
    allStateNames().find(
      ({ code, name }) =>
        code.toLowerCase() === wanted || name.toLowerCase() === wanted,
    )?.code ?? null
  );
}

function placeInText(code: string): string {
  const name = officialStateName(code) ?? code;
  return TAKES_ARTICLE.has(code.toLowerCase()) ? `the ${name}` : name;
}

export function ordinal(value: number): string {
  const mod100 = value % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${value}th`;
  return `${value}${["th", "st", "nd", "rd"][value % 10] ?? "th"}`;
}

/** Job title without the place: "U.S. Representative", "Governor", "Delegate". */
export function officeTitle(seat: OfficeSeat): string {
  switch (seat.office) {
    case "president":
      return "President of the United States";
    case "vice_president":
      return "Vice President of the United States";
    case "us_senate":
      return "U.S. Senator";
    case "governor":
      return "Governor";
    case "us_house": {
      const state = seat.state?.toLowerCase() ?? "";
      if (state === "pr") return "Resident Commissioner";
      return NON_VOTING_STATES.has(state)
        ? "Delegate to the U.S. House"
        : "U.S. Representative";
    }
  }
}

/**
 * Place an office covers: "Georgia's 5th District", "Alaska's At-Large
 * District", "Guam", "Ohio"; null for President and Vice President.
 */
export function seatPlace(seat: OfficeSeat): string | null {
  if (!seat.state) return null;
  const name = officialStateName(seat.state) ?? seat.state;
  if (
    seat.office !== "us_house" ||
    seat.district === null ||
    NON_VOTING_STATES.has(seat.state.toLowerCase())
  )
    return name;
  return seat.district === 0
    ? `${name}'s At-Large District`
    : `${name}'s ${ordinal(seat.district)} District`;
}

/**
 * Full office label: "U.S. Representative, Georgia's 5th District",
 * "U.S. Senator, Ohio", "Governor of Texas", "Delegate to the U.S. House,
 * Guam", "President of the United States".
 */
export function officeLabel(seat: OfficeSeat): string {
  const title = officeTitle(seat);
  if (seat.office === "governor" && seat.state)
    return `${title} of ${placeInText(seat.state)}`;
  const place = seatPlace(seat);
  return place ? `${title}, ${place}` : title;
}

/** Tight-space seat code: "GA-5", "AK-AL", "OH", "GU"; "" for national offices. */
export function seatCode(seat: OfficeSeat): string {
  if (!seat.state) return "";
  const state = seat.state.toUpperCase();
  if (
    seat.office !== "us_house" ||
    seat.district === null ||
    NON_VOTING_STATES.has(seat.state.toLowerCase())
  )
    return state;
  return `${state}-${seat.district === 0 ? "AL" : seat.district}`;
}
