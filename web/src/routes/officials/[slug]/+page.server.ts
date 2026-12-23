import { error } from "@sveltejs/kit";
import type { EntryGenerator, PageServerLoad } from "./$types";
import {
  getLocalOfficial,
  getOfficial,
  loadOfficials,
  officialEntries,
} from "$lib/officials/data.server";
import {
  federalColleagues,
  hasOwnPage,
  localColleagues,
} from "$lib/officials/pages";
import {
  federalView,
  stateOfficialView,
  type OfficialPageData,
} from "$lib/officials/profile";
import { loadOfficialResearch } from "$lib/officials/research.server";
import {
  federalElection,
  stateElection,
} from "$lib/officials/election-rules.server";
import { todayIso } from "$lib/officials/terms";

export const prerender = true;

export const entries: EntryGenerator = () => officialEntries();

export const load: PageServerLoad = async ({
  params,
  fetch,
}): Promise<OfficialPageData> => {
  const today = todayIso();
  const federal = getOfficial(params.slug);
  if (federal) {
    const file = loadOfficials();
    return {
      official: federalView(federal, federalElection(federal)),
      asOf: file.as_of,
      today,
      research: await loadOfficialResearch(federal, fetch),
      colleagues: federalColleagues(federal, file),
      indexable: true,
    };
  }
  const local = getLocalOfficial(params.slug);
  if (!local) error(404, "Not Found");
  const { official, state } = local;
  const place = state.places.get(official.jurisdiction_id);
  const research = await loadOfficialResearch(official, fetch);
  return {
    official: stateOfficialView(
      official,
      state.file.state,
      place,
      !!place && hasOwnPage(place, state),
      stateElection(official, state.file.state, place),
    ),
    asOf: state.file.as_of,
    today,
    research,
    colleagues: localColleagues(official, state),
    // A name, a title and a phone number are not worth a search result; the
    // place page has all three. Keep in step with scripts/generate-sitemap.mjs.
    indexable: research.status === "found",
  };
};
