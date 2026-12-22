/** Builds the state and local search file. Build time only; see localSearch.ts. */
import type { StateData } from "./data.server";
import {
  LOCAL_INDEX_VERSION,
  defaultSlug,
  type LocalSearchIndex,
  type PersonTuple,
} from "./localSearch";
import { hasOwnPage } from "./pages";
import { getSearchTokens } from "$lib/utils/search";

export function buildLocalIndex(
  states: readonly StateData[],
): LocalSearchIndex {
  return {
    v: LOCAL_INDEX_VERSION,
    states: states.map((state) => {
      const code = state.file.state;
      const places = state.file.jurisdictions.filter((place) =>
        hasOwnPage(place, state),
      );
      const placeIndex = new Map(places.map((place, i) => [place.id, i]));
      const titles = new Map<string, number>();
      const people = state.file.officials.map((official): PersonTuple => {
        const area = state.places.get(official.jurisdiction_id);
        const at = placeIndex.get(official.jurisdiction_id) ?? -1;
        const title = [
          official.title,
          official.seat ??
            (area?.kind === "judicial_district" ? area.name : null),
        ]
          .filter(Boolean)
          .join(", ");
        if (!titles.has(title)) titles.set(title, titles.size);
        const known = new Set(getSearchTokens(official.name));
        const words = [
          ...new Set(getSearchTokens(official.aliases.join(" "))),
        ].filter((token) => !known.has(token));
        const slug =
          official.slug ===
          defaultSlug(official.name, at < 0 ? null : places[at].slug, code)
            ? 0
            : official.slug;
        const tuple: PersonTuple = [official.name, titles.get(title)!, at];
        if (slug || words.length > 0) tuple.push(slug);
        if (words.length > 0) tuple.push(words.join(" "));
        return tuple;
      });
      return {
        s: code,
        t: [...titles.keys()],
        p: places.map((place) => [place.slug, place.name]),
        o: people,
      };
    }),
  };
}
