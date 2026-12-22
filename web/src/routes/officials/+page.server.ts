import type { PageServerLoad } from "./$types";
import { allStateData, loadOfficials } from "$lib/officials/data.server";
import { officialsHome, type OfficialsHomeData } from "$lib/officials/pages";
import { todayIso } from "$lib/officials/terms";

export const prerender = true;

export const load: PageServerLoad = (): OfficialsHomeData =>
  officialsHome(loadOfficials(), allStateData(), todayIso());
