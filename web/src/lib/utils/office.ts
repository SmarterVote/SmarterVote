export type OfficeKind =
  | "president"
  | "senate"
  | "house"
  | "governor"
  | "lieutenant_governor"
  | "state_senate"
  | "state_house"
  | "statewide"
  | "local"
  | "other";

const STATE_SENATE = /\bstate senat(?:e|or)|\bstate legislat.*senat/;
const STATE_HOUSE =
  /\bstate (?:house|representative|assembly|legislat)|general assembly|house of delegates/;
const LOCAL =
  /\b(?:mayor|county|city|borough|town(?:ship)?|village|municipal|school|sheriff|alder\w+|council\w*)\b/;
const STATEWIDE =
  /attorney general|secretary of|treasurer|auditor|comptroller|controller|superintendent|commissioner|supreme court/;

/**
 * What kind of office a race is for. `office` is free text from the research
 * model, so match on words rather than one exact spelling; state legislatures
 * must be ruled out before the chamber words. Chamber rules must match
 * `office_group` in shared/forecast_summary.py.
 */
export function classifyOffice(office: string | null | undefined): OfficeKind {
  // Race ids ("ar-state-senate-5-2026") classify by the same words.
  const text = (office ?? "").toLowerCase().replace(/[-_]+/g, " ");
  if (STATE_SENATE.test(text)) return "state_senate";
  if (STATE_HOUSE.test(text)) return "state_house";
  if (/senat(?:e|or)/.test(text)) return "senate";
  // A joint ticket ("Governor and Lieutenant Governor") is a governor race.
  if (/governor|gubernatorial/.test(text.replace(/lieutenant governor/g, "")))
    return "governor";
  if (text.includes("lieutenant governor")) return "lieutenant_governor";
  if (/house|representative|congress/.test(text)) return "house";
  if (LOCAL.test(text)) return "local";
  if (/\bpresident\b/.test(text)) return "president";
  if (STATEWIDE.test(text)) return "statewide";
  return "other";
}

/** Offices filled in a federal election. */
export function isFederalOffice(office: string | null | undefined): boolean {
  return ["president", "senate", "house"].includes(classifyOffice(office));
}

/** Subtitle text for offices whose spelling varies in the data. */
const FULL_NAMES: Partial<Record<OfficeKind, string>> = {
  senate: "U.S. Senate",
  house: "U.S. House",
  governor: "Governor",
  lieutenant_governor: "Lieutenant Governor",
};

/** Badge and filter-chip text. */
const SHORT_NAMES: Partial<Record<OfficeKind, string>> = {
  president: "President",
  senate: "Senate",
  house: "House",
  governor: "Governor",
  lieutenant_governor: "Lt. Governor",
  state_senate: "State Senate",
  state_house: "State House",
};

/** Compact subtitle for an office; anything without a standard name keeps its own text. */
export function officeDisplayName(office: string | null | undefined): string {
  return FULL_NAMES[classifyOffice(office)] ?? (office ?? "").trim();
}

/** Badge text for an office, or null when it has no standard short form. */
export function officeShortName(
  office: string | null | undefined,
): string | null {
  const text = office ?? "";
  if (/attorney general/i.test(text)) return "Atty. General";
  if (/secretary of (the )?(state|commonwealth)/i.test(text))
    return "Sec. of State";
  return SHORT_NAMES[classifyOffice(office)] ?? null;
}
