/** Data and filtering for the /officials/ directory. Safe in client code. */
import type { Official, OfficialOffice, OfficialsFile } from "./types";
import { officeLabel, officialStateName, seatPlace } from "./labels";
import {
  getSearchTokens,
  matchesSearchDoc,
  prepareSearchDoc,
  type SearchDoc,
} from "$lib/utils/search";

/** The only fields sent to the browser for each official. */
export interface OfficialCard {
  slug: string;
  name: string;
  /** Aliases that add a word the name does not have, for search; often absent. */
  aka?: string;
  party: string;
  office: OfficialOffice;
  state: string | null;
  district: number | null;
  image: string | null;
  termEnd: string | null;
}

export type VacantSeat = OfficialsFile["vacancies"][number];

export interface OfficialsDirectoryData {
  asOf: string;
  /** Build date; the browser replaces it with the real one on hydration. */
  today: string;
  cards: OfficialCard[];
  vacancies: VacantSeat[];
}

export const OFFICE_GROUPS: ReadonlyArray<{
  id: OfficeFilter;
  heading: string;
  filterLabel: string;
  offices: readonly OfficialOffice[];
}> = [
  {
    id: "executive",
    heading: "President and Vice President",
    filterLabel: "President and VP",
    offices: ["president", "vice_president"],
  },
  {
    id: "senate",
    heading: "U.S. Senate",
    filterLabel: "Senate",
    offices: ["us_senate"],
  },
  {
    id: "house",
    heading: "U.S. House",
    filterLabel: "House",
    offices: ["us_house"],
  },
  {
    id: "governor",
    heading: "Governors",
    filterLabel: "Governors",
    offices: ["governor"],
  },
];

export type OfficeFilter = "executive" | "senate" | "house" | "governor";

export interface DirectoryFilters {
  query: string;
  office: OfficeFilter | null;
  /** Two-letter code. */
  state: string | null;
  party: string | null;
}

/** Seat order: state name, then district, then surname. */
function compareSeats(a: Official, b: Official): number {
  const states = (officialStateName(a.state) ?? "").localeCompare(
    officialStateName(b.state) ?? "",
    "en",
  );
  return (
    (a.office === b.office
      ? 0
      : Number(b.office === "president") - Number(a.office === "president")) ||
    states ||
    (a.district ?? 0) - (b.district ?? 0) ||
    a.last_name.localeCompare(b.last_name, "en")
  );
}

export function directoryCards(officials: readonly Official[]): OfficialCard[] {
  return [...officials].sort(compareSeats).map((official) => {
    const known = new Set(getSearchTokens(official.name));
    const extra = [
      ...new Set(getSearchTokens(official.aliases.join(" "))),
    ].filter((token) => !known.has(token));
    return {
      slug: official.slug,
      name: official.name,
      ...(extra.length > 0 ? { aka: extra.join(" ") } : {}),
      party: official.party,
      office: official.office,
      state: official.state,
      district: official.district,
      image: official.image_url,
      termEnd: official.term_end,
    };
  });
}

export type OfficialSearchIndex = Map<OfficialCard, SearchDoc>;

export function buildSearchIndex(
  cards: readonly OfficialCard[],
): OfficialSearchIndex {
  return new Map(
    cards.map((card) => [
      card,
      prepareSearchDoc(
        card.name,
        card.aka,
        card.party,
        officeLabel(card),
        officialStateName(card.state),
      ),
    ]),
  );
}

function inOffice(office: OfficialOffice, filter: OfficeFilter | null) {
  if (!filter) return true;
  return OFFICE_GROUPS.find((group) => group.id === filter)!.offices.includes(
    office,
  );
}

export function filterCards(
  cards: readonly OfficialCard[],
  index: OfficialSearchIndex,
  filters: DirectoryFilters,
): OfficialCard[] {
  const terms = getSearchTokens(filters.query);
  return cards.filter(
    (card) =>
      inOffice(card.office, filters.office) &&
      (!filters.state || card.state === filters.state) &&
      (!filters.party || card.party === filters.party) &&
      (terms.length === 0 || matchesSearchDoc(terms, index.get(card)!)),
  );
}

/**
 * Vacant seats under the current filters. A vacancy has no name or party, so
 * searching or filtering by party hides them.
 */
export function filterVacancies(
  vacancies: readonly VacantSeat[],
  filters: DirectoryFilters,
): VacantSeat[] {
  if (filters.party || filters.query.trim()) return [];
  return vacancies.filter(
    (seat) =>
      inOffice(seat.office, filters.office) &&
      (!filters.state || seat.state === filters.state),
  );
}

export interface StateGroup {
  state: string;
  name: string;
  cards: OfficialCard[];
  vacancies: VacantSeat[];
}

/** House members and vacancies by state, in state-name order. */
export function groupByState(
  cards: readonly OfficialCard[],
  vacancies: readonly VacantSeat[],
): StateGroup[] {
  const groups = new Map<string, StateGroup>();
  const group = (code: string | null) => {
    const state = code ?? "";
    let entry = groups.get(state);
    if (!entry) {
      entry = {
        state,
        name: officialStateName(code) ?? "",
        cards: [],
        vacancies: [],
      };
      groups.set(state, entry);
    }
    return entry;
  };
  for (const card of cards) group(card.state).cards.push(card);
  for (const seat of vacancies) group(seat.state).vacancies.push(seat);
  return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
}

/** "U.S. House, Texas's 18th District" or "Governor of Ohio". */
export function vacancyLabel(seat: VacantSeat): string {
  const chamber =
    seat.office === "us_house"
      ? "U.S. House"
      : seat.office === "us_senate"
        ? "U.S. Senate"
        : null;
  return chamber
    ? [chamber, seatPlace(seat)].filter(Boolean).join(", ")
    : officeLabel(seat);
}
