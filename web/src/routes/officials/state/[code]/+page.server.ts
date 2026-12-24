import { error } from "@sveltejs/kit";
import type { EntryGenerator, PageServerLoad } from "./$types";
import {
  getStateData,
  loadOfficials,
  stateEntries,
} from "$lib/officials/data.server";
import { allStateNames } from "$lib/officials/labels";
import { statePage, type StatePageData } from "$lib/officials/pages";
import { todayIso } from "$lib/officials/terms";

export const prerender = true;

export const entries: EntryGenerator = () => stateEntries();

export const load: PageServerLoad = ({ params }): StatePageData => {
  // Lower case only, so each state has one URL.
  const known = allStateNames().some(
    ({ code }) => code.toLowerCase() === params.code,
  );
  if (!known) error(404, "Not Found");
  return statePage(
    params.code,
    loadOfficials(),
    getStateData(params.code),
    todayIso(),
  );
};
