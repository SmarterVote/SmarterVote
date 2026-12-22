import { json } from "@sveltejs/kit";
import { allStateData } from "$lib/officials/data.server";
import { buildLocalIndex } from "$lib/officials/localIndex";

// Written to build/search-index-local.json; see localSearch.ts.
export const prerender = true;

export const GET = () => json(buildLocalIndex(allStateData()));
