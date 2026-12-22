import { error } from "@sveltejs/kit";
import type { EntryGenerator, PageServerLoad } from "./$types";
import {
  getOfficial,
  loadOfficials,
  officialEntries,
} from "$lib/officials/data.server";
import {
  officialResearchPayload,
  type OfficialPageData,
  type OfficialResearchState,
} from "$lib/officials/profile";
import { matchOfficialResearch } from "$lib/officials/research";
import { todayIso } from "$lib/officials/terms";
import type { Official } from "$lib/officials/types";
import { loadPrerenderRace, loadPrerenderSummaries } from "$lib/prerenderData";

export const prerender = true;

export const entries: EntryGenerator = () => officialEntries();

async function loadResearch(
  official: Official,
  fetchFn: typeof fetch,
): Promise<OfficialResearchState> {
  let href: string | null = null;
  try {
    const match = matchOfficialResearch(
      official,
      await loadPrerenderSummaries(fetchFn),
      loadOfficials().officials,
    );
    if (!match) return { status: "none" };
    href = `/races/${match.raceId}/${match.candidateSlug}/`;
    const research = officialResearchPayload(
      await loadPrerenderRace(match.raceId, fetchFn),
      match.candidateSlug,
    );
    if (research) return { status: "found", research };
    // The summary lists someone the race file does not: trust neither.
    return { status: "unavailable", href: `/races/${match.raceId}/` };
  } catch (err) {
    console.error(`Failed to load research for ${official.slug}:`, err);
    return { status: "unavailable", href };
  }
}

export const load: PageServerLoad = async ({
  params,
  fetch,
}): Promise<OfficialPageData> => {
  const official = getOfficial(params.slug);
  if (!official) error(404, "Not Found");
  return {
    official,
    asOf: loadOfficials().as_of,
    today: todayIso(),
    research: await loadResearch(official, fetch),
  };
};
