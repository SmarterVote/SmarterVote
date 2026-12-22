import type { PageServerLoad } from "./$types";
import { loadOfficials } from "$lib/officials/data.server";
import {
  directoryCards,
  type OfficialsDirectoryData,
} from "$lib/officials/directory";
import { todayIso } from "$lib/officials/terms";

export const prerender = true;

export const load: PageServerLoad = (): OfficialsDirectoryData => {
  const file = loadOfficials();
  return {
    asOf: file.as_of,
    today: todayIso(),
    cards: directoryCards(file.officials),
    vacancies: file.vacancies,
  };
};
