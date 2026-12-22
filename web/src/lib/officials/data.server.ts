/**
 * Build-time access to the officials files. The `.server` suffix makes
 * SvelteKit refuse to bundle this module, and the JSON it imports, into client
 * code: pages must send only the fields they show.
 */
import data from "./officials.json";
import type { Official, OfficialsFile } from "./types";
import type {
  Jurisdiction,
  StateOfficial,
  StateOfficialsFile,
} from "./state-types";
import { allStateNames } from "./labels";
import { hasOwnPage } from "./pages";

const file = data as unknown as OfficialsFile;
const bySlug = new Map(
  file.officials.map((official) => [official.slug, official]),
);

/** A state file with the lookups its pages need. */
export interface StateData {
  file: StateOfficialsFile;
  places: Map<string, Jurisdiction>;
  /** Officials by jurisdiction id. */
  officials: Map<string, StateOfficial[]>;
}

export function indexStateFile(stateFile: StateOfficialsFile): StateData {
  const officials = new Map<string, StateOfficial[]>();
  for (const official of stateFile.officials) {
    const list = officials.get(official.jurisdiction_id);
    if (list) list.push(official);
    else officials.set(official.jurisdiction_id, [official]);
  }
  return {
    file: stateFile,
    places: new Map(stateFile.jurisdictions.map((place) => [place.id, place])),
    officials,
  };
}

// Whatever files the folder holds when the site is built; none is fine.
const stateFiles = new Map(
  Object.values(
    import.meta.glob<StateOfficialsFile>("./states/*.json", {
      eager: true,
      import: "default",
    }),
  ).map((stateFile) => [
    stateFile.state.toLowerCase(),
    indexStateFile(stateFile),
  ]),
);

const localBySlug = new Map(
  [...stateFiles.values()].flatMap((state) =>
    state.file.officials.map(
      (official) => [official.slug, { official, state }] as const,
    ),
  ),
);

export function loadOfficials(): OfficialsFile {
  return file;
}

export function getOfficial(slug: string): Official | null {
  return bySlug.get(slug) ?? null;
}

/** State and local data for a two-letter code, or null when not collected. */
export function getStateData(code: string): StateData | null {
  return stateFiles.get(code.toLowerCase()) ?? null;
}

export function allStateData(): StateData[] {
  return [...stateFiles.values()];
}

export function getLocalOfficial(
  slug: string,
): { official: StateOfficial; state: StateData } | null {
  return localBySlug.get(slug) ?? null;
}

/** County, city or school district by its URL, or null when it has no page. */
export function getPlace(
  code: string,
  slug: string,
): { place: Jurisdiction; state: StateData } | null {
  const state = getStateData(code);
  const place = state?.file.jurisdictions.find((entry) => entry.slug === slug);
  return state && place && hasOwnPage(place, state) ? { place, state } : null;
}

/**
 * Prerender entries. Same switch as the race and candidate routes
 * (prerenderData.ts): the crawl build and production, which sets
 * VITE_PRERENDER_RACES, render them all; other builds stay fast.
 */
function whenPrerendering<T>(entries: () => T[]): T[] {
  return import.meta.env.MODE === "crawl" ||
    import.meta.env.VITE_PRERENDER_RACES === "true"
    ? entries()
    : [];
}

export function officialEntries(): Array<{ slug: string }> {
  return whenPrerendering(() =>
    [...bySlug.keys(), ...localBySlug.keys()].map((slug) => ({ slug })),
  );
}

export function stateEntries(): Array<{ code: string }> {
  return whenPrerendering(() =>
    allStateNames().map(({ code }) => ({ code: code.toLowerCase() })),
  );
}

export function placeEntries(): Array<{ code: string; place: string }> {
  return whenPrerendering(() =>
    [...stateFiles].flatMap(([code, state]) =>
      state.file.jurisdictions
        .filter((place) => hasOwnPage(place, state))
        .map((place) => ({ code, place: place.slug })),
    ),
  );
}

/** The counties with a file of their places' officials (countyPlaces). */
export function countyEntries(): Array<{ code: string; place: string }> {
  return placeEntries().filter(
    ({ code, place }) => getPlace(code, place)?.place.kind === "county",
  );
}
