import { error } from "@sveltejs/kit";
import type { EntryGenerator, PageServerLoad } from "./$types";
import { getPlace, placeEntries } from "$lib/officials/data.server";
import { placePage, type PlacePageData } from "$lib/officials/pages";
import { todayIso } from "$lib/officials/terms";

export const prerender = true;

export const entries: EntryGenerator = () => placeEntries();

export const load: PageServerLoad = ({ params }): PlacePageData => {
  const found =
    params.code === params.code.toLowerCase()
      ? getPlace(params.code, params.place)
      : null;
  if (!found) error(404, "Not Found");
  return placePage(found.place, found.state, todayIso());
};
