/**
 * Search over state and local officials and the places they serve.
 *
 * Kept apart from the header's main index (`$lib/utils/searchIndex`): one state
 * can hold more people than every race on the site, so this file is fetched
 * after the main one, and only when the main one says it exists.
 */
import { allStateNames, officialStateName } from "./labels";
import { officialPath, placePath, statePath } from "./paths";
import { candidateSlug } from "$lib/utils/format";
import {
  getSearchTokens,
  matchesSearchDoc,
  normalizeSearchText,
  prepareSearchDoc,
  type SearchDoc,
} from "$lib/utils/search";
import {
  nameMatchScore,
  parseSearchQuery,
  textScore,
  type PersonHit,
} from "$lib/utils/searchIndex";

export const LOCAL_INDEX_VERSION = 1;
export const LOCAL_INDEX_PATH = "/search-index-local.json";

/** name, index into `t`, index into `p` (-1: statewide), then rarely set parts. */
export type PersonTuple = [
  name: string,
  title: number,
  place: number,
  /** Profile slug, or 0 when it is `defaultSlug`. */
  slug?: string | 0,
  /** Alias words the name does not have. */
  words?: string,
];

/** Short keys and shared tables keep thousands of people small. */
export interface LocalSearchState {
  /** Two-letter code. */
  s: string;
  /** Office titles with their seats: "Justice of the Peace, District 5". */
  t: string[];
  /** Places with a page, as [slug, name]. */
  p: Array<[string, string]>;
  /** People. */
  o: PersonTuple[];
}

export interface LocalSearchIndex {
  v: number;
  states: LocalSearchState[];
}

/** The slug the generator gives a name in a place, before any collision. */
export function defaultSlug(name: string, place: string | null, state: string) {
  return [candidateSlug(name), place, state.toLowerCase()]
    .filter(Boolean)
    .join("-");
}

export interface PlaceHit {
  name: string;
  /** "Arkansas" for a place; "Officials by state" for a state. */
  detail: string;
  href: string;
  score: number;
}

interface PreparedPerson {
  name: string;
  label: string;
  href: string;
  state: string;
  nameDoc: SearchDoc;
  officeDoc: SearchDoc;
  /** Name and office words together, built only when the name matches. */
  words: string;
}

export interface PreparedLocalIndex {
  people: PreparedPerson[];
  places: Array<Omit<PlaceHit, "score"> & { text: string; doc: SearchDoc }>;
}

export function prepareLocalIndex(
  index: LocalSearchIndex | null,
): PreparedLocalIndex {
  const places: PreparedLocalIndex["places"] = allStateNames().map(
    ({ code, name }) => ({
      name,
      detail: "State officials and Congress",
      href: statePath(code),
      text: normalizeSearchText(name),
      doc: prepareSearchDoc(name),
    }),
  );
  const people: PreparedPerson[] = [];
  for (const state of index?.states ?? []) {
    const stateName = officialStateName(state.s) ?? state.s;
    for (const [slug, name] of state.p)
      places.push({
        name,
        detail: stateName,
        href: placePath(state.s, slug),
        text: normalizeSearchText(name),
        doc: prepareSearchDoc(name, stateName),
      });
    // Hundreds of people share an office and place: normalize each pair once.
    const offices = new Map<string, { label: string; doc: SearchDoc }>();
    for (const [name, title, place, slug, words] of state.o) {
      const key = `${title}|${place}`;
      let office = offices.get(key);
      if (!office) {
        const label = [state.t[title], state.p[place]?.[1], stateName]
          .filter(Boolean)
          .join(", ");
        office = { label, doc: prepareSearchDoc(label) };
        offices.set(key, office);
      }
      people.push({
        name,
        label: office.label,
        href: officialPath(
          slug || defaultSlug(name, state.p[place]?.[0] ?? null, state.s),
        ),
        state: state.s.toLowerCase(),
        nameDoc: prepareSearchDoc(name, words),
        officeDoc: office.doc,
        words: words ?? "",
      });
    }
  }
  return { people, places };
}

function searchPlaces(
  places: PreparedLocalIndex["places"],
  query: string,
  terms: string[],
): PlaceHit[] {
  const wanted = normalizeSearchText(query);
  const hits: PlaceHit[] = [];
  for (const { text, doc, ...place } of places) {
    if (!matchesSearchDoc(terms, doc)) continue;
    // The state's own words match every place in it; only a name counts.
    const named = getSearchTokens(text);
    if (!terms.some((term) => named.some((word) => word.startsWith(term))))
      continue;
    const score = text === wanted ? 300 : text.startsWith(wanted) ? 200 : 100;
    hits.push({ ...place, score });
  }
  return hits.sort(
    (a, b) => b.score - a.score || a.name.length - b.name.length,
  );
}

export interface LocalResults {
  people: PersonHit[];
  places: PlaceHit[];
}

export function searchLocal(
  prepared: PreparedLocalIndex,
  query: string,
  limit = 5,
): LocalResults {
  const parsed = parseSearchQuery(query);
  if (parsed.terms.length === 0) return { people: [], places: [] };
  // A district code or a state on its own names seats in Congress, or a place.
  const placeOnly =
    parsed.state !== null && (parsed.district !== null || !parsed.rest.length);
  const people: PersonHit[] = [];
  if (!placeOnly)
    for (const person of prepared.people) {
      const score = Math.max(
        nameMatchScore(parsed, person.nameDoc, () =>
          prepareSearchDoc(person.name, person.words, person.label),
        ),
        textScore(parsed, person.officeDoc, person.state),
      );
      if (score > 0)
        people.push({
          name: person.name,
          label: person.label,
          href: person.href,
          score,
        });
    }
  people.sort((a, b) => b.score - a.score);
  return {
    people: people.slice(0, limit),
    places:
      parsed.district === null
        ? searchPlaces(prepared.places, query, parsed.terms).slice(0, limit)
        : [],
  };
}

/** Federal and local people in one ranking; federal first among equals. */
export function mergePeople(
  federal: readonly PersonHit[],
  local: readonly PersonHit[],
  limit: number,
): PersonHit[] {
  return [...federal, ...local]
    .sort((a, b) => b.score - a.score)
    .slice(0, limit);
}
