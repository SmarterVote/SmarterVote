/**
 * Build-time access to the officials file. The `.server` suffix makes
 * SvelteKit refuse to bundle this module, and the ~600-record JSON it imports,
 * into client code: pages must send only the fields they show.
 */
import data from "./officials.json";
import type { Official, OfficialsFile } from "./types";

const file = data as unknown as OfficialsFile;
const bySlug = new Map(
  file.officials.map((official) => [official.slug, official]),
);

export function loadOfficials(): OfficialsFile {
  return file;
}

export function getOfficial(slug: string): Official | null {
  return bySlug.get(slug) ?? null;
}

/**
 * Prerender entries for every official. Same switch as the race and candidate
 * routes (prerenderData.ts): the crawl build and production, which sets
 * VITE_PRERENDER_RACES, render them all; other builds stay fast.
 */
export function officialEntries(): Array<{ slug: string }> {
  const enabled =
    import.meta.env.MODE === "crawl" ||
    import.meta.env.VITE_PRERENDER_RACES === "true";
  return enabled ? file.officials.map(({ slug }) => ({ slug })) : [];
}
