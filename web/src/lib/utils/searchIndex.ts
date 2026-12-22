/**
 * Header search: a compact index of races, candidates and sitting officials,
 * and relevance ranking over it.
 *
 * The index is built at build time (src/routes/search-index.json/+server.ts,
 * prerendered) so the header no longer downloads the full ~2 MB
 * summaries.json on the first keystroke. The same builder runs in the browser
 * as a fallback when the prebuilt file is unavailable (local dev without
 * data, an older deployment).
 */
import {
  officeLabel,
  officialStateName,
  type OfficeSeat,
} from "$lib/officials/labels";
import { officialPath } from "$lib/officials/paths";
import type { Official } from "$lib/officials/types";
import type { RaceSummary } from "$lib/types";
import {
  officeDisplayName,
  raceShortLabel,
} from "$lib/utils/forecastPresentation";
import { candidateSlug } from "$lib/utils/format";
import { raceDisplayTitle } from "$lib/utils/raceTitle";
import {
  getSearchTokens,
  matchesSearchDoc,
  normalizeSearchText,
  prepareSearchDoc,
  type SearchDoc,
} from "$lib/utils/search";
import { STATE_NAMES_BY_CODE } from "$lib/utils/states";

export const SEARCH_INDEX_VERSION = 1;

/** One race in the index. Short keys keep the file small. */
export interface SearchIndexRace {
  /** Race id (also the URL slug). */
  i: string;
  /** Display title. */
  t: string;
  /** Subtitle ("U.S. Senate · Texas"). */
  s: string;
  /** Short code: "TX-10", "TX-AL" for a House seat, "TX" for statewide. */
  c: string;
  /** Office kind: S(enate), G(overnor), H(ouse) or O(ther). */
  o: "S" | "G" | "H" | "O";
  /** Extra normalized search words (beyond those in `t` and `s`). */
  w: string;
  /** Candidates as [name, party]. */
  p: Array<[string, string] | [string]>;
}

/** One sitting official. Same short keys as a race. */
export interface SearchIndexOfficial {
  /** Name. */
  n: string;
  /** Profile slug, only when it is not the slug of `n` (see officialSlug). */
  i?: string;
  /** Office kind: S, G and H as for races, P(resident) or V(ice President). */
  o: "S" | "G" | "H" | "P" | "V";
  /** Short code as for races ("GA-05", "WY-AL", "GA"); "" when nationwide. */
  c: string;
  /** Party. */
  p: string;
  /** Extra normalized name words (from aliases); omitted when there are none. */
  w?: string;
}

export interface SearchIndex {
  v: number;
  races: SearchIndexRace[];
  /** Absent from an index built before official pages existed. */
  officials?: SearchIndexOfficial[];
  /** 1 when state and local officials are in a second file (localSearch.ts). */
  local?: 1;
}

function officeKind(office: string | null | undefined): SearchIndexRace["o"] {
  const o = (office ?? "").toLowerCase();
  if (o.includes("senate") || o.includes("senator")) return "S";
  if (o.includes("governor") || o.includes("gubernatorial")) return "G";
  if (o.includes("house") || o.includes("representative")) return "H";
  return "O";
}

/** Words of `values` not already among the words of `known`, de-duplicated. */
function extraWords(
  known: string[],
  ...values: Array<string | null | undefined>
): string {
  const seen = new Set<string>(
    known.flatMap((value) => getSearchTokens(value)),
  );
  const extra: string[] = [];
  for (const value of values) {
    for (const token of getSearchTokens(value ?? "")) {
      if (seen.has(token)) continue;
      seen.add(token);
      extra.push(token);
    }
  }
  return extra.join(" ");
}

const OFFICIAL_KINDS: Record<Official["office"], SearchIndexOfficial["o"]> = {
  president: "P",
  vice_president: "V",
  us_senate: "S",
  us_house: "H",
  governor: "G",
};
const OFFICE_BY_KIND = Object.fromEntries(
  Object.entries(OFFICIAL_KINDS).map(([office, kind]) => [kind, office]),
) as Record<SearchIndexOfficial["o"], Official["office"]>;

function officialEntry(official: Official): SearchIndexOfficial {
  const state = official.state?.toUpperCase() ?? "";
  const isHouse = official.office === "us_house";
  const district = official.district
    ? String(official.district).padStart(2, "0")
    : "AL";
  const words = extraWords([official.name], ...official.aliases);
  return {
    n: official.name,
    ...(official.slug === candidateSlug(official.name)
      ? {}
      : { i: official.slug }),
    o: OFFICIAL_KINDS[official.office],
    c: isHouse ? `${state}-${district}` : state,
    p: official.party,
    ...(words ? { w: words } : {}),
  };
}

export function officialSlug(entry: SearchIndexOfficial): string {
  return entry.i ?? candidateSlug(entry.n);
}

function officialSeat({ o, c }: SearchIndexOfficial): OfficeSeat {
  const [state, district] = c.split("-");
  return {
    office: OFFICE_BY_KIND[o],
    state: state || null,
    district: district ? Number(district.replace("AL", "0")) : null,
  };
}

/** "U.S. Representative, Georgia's 5th District", "U.S. Senator, Ohio". */
export function officialSearchLabel(entry: SearchIndexOfficial): string {
  return officeLabel(officialSeat(entry));
}

export function buildSearchIndex(
  races: RaceSummary[],
  officials: Official[] = [],
  hasLocal = false,
): SearchIndex {
  return {
    ...(hasLocal ? { local: 1 as const } : {}),
    ...(officials.length ? { officials: officials.map(officialEntry) } : {}),
    v: SEARCH_INDEX_VERSION,
    races: races.map((race) => {
      const code = raceShortLabel(race) ?? "";
      const title = raceDisplayTitle(race);
      const subtitle = [officeDisplayName(race.office), race.state]
        .filter(Boolean)
        .join(" · ");
      return {
        i: race.id,
        t: title,
        s: subtitle,
        c: code,
        o: officeKind(race.office),
        // The code is indexed as words too ("tx 10"), so "TX-10" matches.
        w: extraWords(
          [title, subtitle],
          race.title,
          race.office,
          race.state,
          race.jurisdiction,
          code,
        ),
        p: (race.candidates ?? []).map((candidate) =>
          candidate.party
            ? ([candidate.name, candidate.party] as [string, string])
            : ([candidate.name] as [string]),
        ),
      };
    }),
  };
}

// ---------------------------------------------------------------------------
// Query parsing
// ---------------------------------------------------------------------------

const YEAR_TOKEN = /^(19|20)\d\d$/;
const STATE_ENTRIES = Object.entries(STATE_NAMES_BY_CODE).map(
  ([code, name]) => ({ code, words: normalizeSearchText(name).split(" ") }),
);

export interface ParsedSearchQuery {
  /** Query words with election years removed ("2026" is on every race). */
  terms: string[];
  /** Two-letter code when the query names a state ("texas", "TX", "new york"). */
  state: string | null;
  /** House district number when the query is a district ("TX-10", "nebraska 2"). */
  district: number | null;
  /** Words left after the state and district. */
  rest: string[];
}

function leadingState(terms: string[]): { code: string; used: number } | null {
  let best: { code: string; used: number } | null = null;
  for (const { code, words } of STATE_ENTRIES) {
    if (
      words.length <= terms.length &&
      words.every((word, index) => terms[index] === word) &&
      (!best || words.length > best.used)
    ) {
      best = { code, used: words.length };
    }
  }
  if (!best && terms[0] && STATE_NAMES_BY_CODE[terms[0]]) {
    best = { code: terms[0], used: 1 };
  }
  return best;
}

export function parseSearchQuery(query: string): ParsedSearchQuery {
  let terms = getSearchTokens(query).filter((term) => !YEAR_TOKEN.test(term));
  // "tx10" -> "tx 10"
  terms = terms.flatMap((term) => {
    const glued = term.match(/^([a-z]{2})(\d{1,2})$/);
    return glued && STATE_NAMES_BY_CODE[glued[1]]
      ? [glued[1], glued[2]]
      : [term];
  });
  const state = leadingState(terms);
  let rest = state ? terms.slice(state.used) : terms;
  let district: number | null = null;
  if (state && rest.length >= 1) {
    const last = rest[rest.length - 1];
    const words = rest.join(" ");
    if (/^\d{1,2}(st|nd|rd|th)?$/.test(last) && rest.length <= 2) {
      // "tx 10", "texas district 10", "nebraska 2nd"
      if (rest.length === 1 || /^(district|cd|house)$/.test(rest[0])) {
        district = Number(last.replace(/\D/g, ""));
        rest = [];
      }
    } else if (/^(al|at large)$/.test(words)) {
      district = 0;
      rest = [];
    }
  }
  return { terms, state: state?.code ?? null, district, rest };
}

// ---------------------------------------------------------------------------
// Ranking
// ---------------------------------------------------------------------------

export interface PreparedSearchRace {
  entry: SearchIndexRace;
  doc: SearchDoc;
  state: string | null;
  district: number | null;
  candidates: Array<{
    name: string;
    party?: string;
    nameDoc: SearchDoc;
    doc: SearchDoc;
  }>;
}

export interface PreparedSearchOfficial {
  entry: SearchIndexOfficial;
  state: string | null;
  district: number | null;
  nameDoc: SearchDoc;
  /** Office and place words, without the name or party. */
  officeDoc: SearchDoc;
  doc: SearchDoc;
}

export interface PreparedSearchIndex {
  races: PreparedSearchRace[];
  officials: PreparedSearchOfficial[];
}

/** "GA-05" -> { state: "ga", district: 5 }; "WY-AL" is district 0. */
function parseSeatCode(code: string): {
  state: string | null;
  district: number | null;
} {
  const [stateCode, districtCode] = code.toLowerCase().split("-");
  return {
    state: stateCode && STATE_NAMES_BY_CODE[stateCode] ? stateCode : null,
    district:
      districtCode === "al" ? 0 : districtCode ? Number(districtCode) : null,
  };
}

/** Words people use for an office beyond its title. */
const OFFICIAL_OFFICE_WORDS: Record<SearchIndexOfficial["o"], string> = {
  P: "president white house",
  V: "vice president vp",
  S: "senate congress",
  G: "",
  H: "house congress congressman congresswoman",
};

export function prepareSearchIndex(index: SearchIndex): PreparedSearchIndex {
  return {
    races: index.races.map(prepareRace),
    officials: (index.officials ?? []).map(prepareOfficial),
  };
}

function prepareOfficial(entry: SearchIndexOfficial): PreparedSearchOfficial {
  const seat = parseSeatCode(entry.c);
  const office = [
    officialSearchLabel(entry),
    OFFICIAL_OFFICE_WORDS[entry.o],
    entry.c,
    officialStateName(entry.c.split("-")[0]),
  ];
  return {
    entry,
    ...seat,
    nameDoc: prepareSearchDoc(entry.n, entry.w),
    officeDoc: prepareSearchDoc(...office),
    doc: prepareSearchDoc(entry.n, entry.w, entry.p, ...office),
  };
}

function prepareRace(entry: SearchIndexRace): PreparedSearchRace {
  const doc = prepareSearchDoc(entry.t, entry.s, entry.w);
  return {
    entry,
    doc,
    ...parseSeatCode(entry.c),
    candidates: entry.p.map(([name, party]) => ({
      name,
      party,
      nameDoc: prepareSearchDoc(name),
      doc: prepareSearchDoc(name, party, entry.t, entry.s, entry.w),
    })),
  };
}

/** How well one term matches a doc: 3 exact word, 2 word prefix, 1 substring. */
function termQuality(term: string, doc: SearchDoc): number {
  if (doc.tokens.includes(term)) return 3;
  if (/^\d+$/.test(term)) return 0;
  if (doc.tokens.some((token) => token.startsWith(term))) return 2;
  if (term.length >= 3 && doc.text.includes(term)) return 1;
  return 0;
}

export interface SearchResults {
  races: SearchIndexRace[];
  candidates: Array<{
    name: string;
    party?: string;
    raceId: string;
    raceTitle: string;
  }>;
  officials: SearchIndexOfficial[];
  /** Distinct races matched by either list (what the directory would show). */
  totalRaces: number;
}

/** A sitting official of any level, ready to list and rank. */
export interface PersonHit {
  name: string;
  /** Office and place: "U.S. Senator, Ohio". */
  label: string;
  party?: string;
  href: string;
  score: number;
}

/**
 * Points for a person whose name matches every query word somewhere. `doc` may
 * be built on demand: most names fail before it is needed.
 */
export function nameMatchScore(
  { terms, district }: ParsedSearchQuery,
  nameDoc: SearchDoc,
  doc: SearchDoc | (() => SearchDoc),
): number {
  // A district code names a seat: "GA-5" is not a search for people whose
  // name starts with "Ga" and whose district is a 5th.
  if (district !== null) return 0;
  // A person is a hit when the query names them; "Texas" alone should not
  // list every candidate running in Texas.
  const nameScores = terms.map((term) => termQuality(term, nameDoc));
  if (!nameScores.some((value) => value >= 2)) return 0;
  if (!matchesSearchDoc(terms, typeof doc === "function" ? doc() : doc))
    return 0;
  const allName = nameScores.every((value) => value >= 2);
  const firstNamePrefix = nameDoc.tokens[0]?.startsWith(terms[0]);
  return (
    100 +
    (allName ? 100 : 0) +
    (firstNamePrefix ? 20 : 0) +
    nameScores.reduce((sum, value) => sum + value, 0) * 10
  );
}

/**
 * Seat score shared by races and officials for a query that is only a place:
 * the exact seat for a district code, otherwise the state's statewide offices
 * and then its House seats in order. Null when the query is not just a place.
 */
function placeScore(
  parsed: ParsedSearchQuery,
  seat: { state: string | null; district: number | null },
  statewide: boolean,
): number | null {
  if (!parsed.state || (parsed.district === null && parsed.rest.length > 0))
    return null;
  if (seat.state !== parsed.state) return 0;
  // A district code ("TX-10", "nebraska 2"): exactly that seat.
  if (parsed.district !== null)
    return seat.district === parsed.district ? 1000 : 0;
  // A state on its own: statewide offices first, then House seats in order.
  return statewide ? 600 : 300 - (seat.district ?? 0) * 0.01;
}

export function textScore(
  parsed: ParsedSearchQuery,
  doc: SearchDoc,
  state: string | null,
): number {
  if (!matchesSearchDoc(parsed.terms, doc)) return 0;
  return (
    100 +
    (parsed.state !== null && state === parsed.state ? 200 : 0) +
    parsed.terms.reduce((sum, term) => sum + termQuality(term, doc), 0)
  );
}

type OfficialHit = { entry: SearchIndexOfficial; score: number };

function searchOfficials(
  officials: PreparedSearchOfficial[],
  parsed: ParsedSearchQuery,
  limit: number,
): OfficialHit[] {
  const hits: OfficialHit[] = [];
  for (const official of officials) {
    const { entry, nameDoc, officeDoc, doc } = official;
    const statewide = entry.o === "S" || entry.o === "G";
    const place = placeScore(parsed, official, statewide);
    const score = Math.max(
      place ?? textScore(parsed, officeDoc, official.state),
      nameMatchScore(parsed, nameDoc, doc),
    );
    if (score > 0) hits.push({ entry, score });
  }
  // Stable sort keeps file order among equal scores.
  hits.sort((a, b) => b.score - a.score);
  return hits.slice(0, limit);
}

/** Members of Congress, governors, the President and Vice President. */
export function searchFederalOfficials(
  prepared: PreparedSearchIndex,
  query: string,
  limit = 5,
): PersonHit[] {
  const parsed = parseSearchQuery(query);
  if (parsed.terms.length === 0) return [];
  return searchOfficials(prepared.officials, parsed, limit).map(
    ({ entry, score }) => ({
      name: entry.n,
      label: officialSearchLabel(entry),
      party: entry.p,
      href: officialPath(officialSlug(entry)),
      score,
    }),
  );
}

export function searchIndex(
  prepared: PreparedSearchIndex,
  query: string,
  limit = 5,
): SearchResults {
  const parsed = parseSearchQuery(query);
  const { terms } = parsed;
  if (terms.length === 0)
    return { races: [], candidates: [], officials: [], totalRaces: 0 };

  const raceHits: Array<{ entry: SearchIndexRace; score: number }> = [];
  const candidateHits: Array<{
    result: SearchResults["candidates"][number];
    score: number;
  }> = [];
  const matchedRaceIds = new Set<string>();

  for (const race of prepared.races) {
    const statewide = race.entry.o === "S" || race.entry.o === "G";
    const score =
      placeScore(parsed, race, statewide) ??
      textScore(parsed, race.doc, race.state);
    if (score > 0) {
      raceHits.push({ entry: race.entry, score });
      matchedRaceIds.add(race.entry.i);
    }

    for (const candidate of race.candidates) {
      const score = nameMatchScore(parsed, candidate.nameDoc, candidate.doc);
      if (score === 0) continue;
      candidateHits.push({
        result: {
          name: candidate.name,
          party: candidate.party,
          raceId: race.entry.i,
          raceTitle: race.entry.t,
        },
        score,
      });
      matchedRaceIds.add(race.entry.i);
    }
  }

  // Stable sorts keep catalog order among equal scores.
  raceHits.sort((a, b) => b.score - a.score);
  candidateHits.sort((a, b) => b.score - a.score);
  return {
    races: raceHits.slice(0, limit).map((hit) => hit.entry),
    candidates: candidateHits.slice(0, limit).map((hit) => hit.result),
    officials: searchOfficials(prepared.officials, parsed, limit).map(
      (hit) => hit.entry,
    ),
    totalRaces: matchedRaceIds.size,
  };
}
