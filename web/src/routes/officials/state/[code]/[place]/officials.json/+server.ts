import { error, json } from "@sveltejs/kit";
import type { EntryGenerator, RequestHandler } from "./$types";
import { countyEntries, getPlace } from "$lib/officials/data.server";
import { countyPlaces } from "$lib/officials/pages";

/** One file per county, so an address lookup downloads its own area only. */
export const prerender = true;

export const entries: EntryGenerator = () => countyEntries();

export const GET: RequestHandler = ({ params }) => {
  const found = getPlace(params.code, params.place);
  if (found?.place.kind !== "county") error(404, "Not Found");
  return json(countyPlaces(found.place, found.state));
};
