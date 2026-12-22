import type { EntryGenerator, PageServerLoad } from "./$types";
import {
  candidateEntries,
  loadPrerenderRace,
  loadPrerenderSummaries,
} from "$lib/prerenderData";
import { getOfficial, loadOfficials } from "$lib/officials/data.server";
import { officeLabel } from "$lib/officials/labels";
import { officialPath } from "$lib/officials/paths";
import { matchCandidateToOfficial } from "$lib/officials/research";
import type { RaceSummary } from "$lib/types";
import { candidateSlug } from "$lib/utils/format";
import { candidatePagePayload } from "$lib/utils/racePage";

export const prerender = true;

export const entries: EntryGenerator = async () => candidateEntries();

// Every candidate page asks, so the ~2 MB file is parsed once per build.
let summaries: Promise<RaceSummary[]> | undefined;

/**
 * The office this candidate holds today, matched at build time so the browser
 * never downloads the officials file. A failure only drops the link.
 */
async function currentOffice(
  raceId: string,
  slug: string,
  fetchFn: typeof fetch,
): Promise<{
  label: string;
  href: string;
  termEnd: string | null;
  asOf: string;
} | null> {
  const { officials, as_of: asOf } = loadOfficials();
  if (officials.length === 0) return null;
  try {
    const races = await (summaries ??= loadPrerenderSummaries(fetchFn));
    const race = races.find((entry) => entry.id === raceId);
    const candidate = race?.candidates.find(
      (entry) => candidateSlug(entry.name) === slug,
    );
    if (!race || !candidate) return null;
    const match = matchCandidateToOfficial(race, candidate, officials, races);
    const official = match && getOfficial(match);
    return official
      ? {
          label: officeLabel(official),
          href: officialPath(official.slug),
          termEnd: official.term_end,
          asOf,
        }
      : null;
  } catch (error) {
    summaries = undefined;
    console.warn(`Could not match ${raceId}/${slug} to an official:`, error);
    return null;
  }
}

// Build-time only, and read straight from the published file rather than a
// module-level cache: a cached promise skipped SvelteKit's fetch during
// prerender, so the page shipped without data and blocked hydration on a
// browser fetch. Only this candidate is embedded in full.
export const load: PageServerLoad = async ({ params, fetch }) => {
  try {
    const race = await loadPrerenderRace(params.slug, fetch);
    return {
      prerenderedRace: candidatePagePayload(race, params.candidate),
      currentOffice: await currentOffice(params.slug, params.candidate, fetch),
    };
  } catch (error) {
    console.error(
      `Failed to load prerendered race ${params.slug} for candidate:`,
      error,
    );
    return { prerenderedRace: null, currentOffice: null };
  }
};
