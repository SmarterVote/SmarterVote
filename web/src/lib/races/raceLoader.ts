import { goto } from "$app/navigation";
import { writable, type Readable } from "svelte/store";
import { getDraftRace, getRace } from "$lib/api";
import type { Race } from "$lib/types";
import { isNotFoundError } from "$lib/utils/racePage";
import { safeDecode } from "$lib/utils/url";

export interface RaceLoadState {
  race: Race | null;
  status: "loading" | "ready" | "not-found" | "error";
  /** An unpublished draft is on screen (or being fetched). */
  isDraft: boolean;
}

export interface RaceLoader extends Readable<RaceLoadState> {
  /** Follow the address bar. Browser only; call it whenever an argument changes. */
  sync: (slug: string, url: URL, embedded?: Race | null) => Promise<void>;
}

/**
 * The race a race page shows. A race embedded by the build renders as is;
 * drafts, and pages built without data, are fetched in the browser. A failed
 * draft falls back to the published race once.
 */
export function createRaceLoader(initial?: Race | null): RaceLoader {
  let state: RaceLoadState = {
    race: initial ?? null,
    status: initial ? "ready" : "loading",
    isDraft: false,
  };
  const { subscribe, set } = writable(state);
  const update = (patch: Partial<RaceLoadState>) =>
    set((state = { ...state, ...patch }));

  let loadedSlug: string | null = null;
  let loadedDraft = false;
  let rejectedDraftSlug: string | null = null;
  let requestId = 0;

  async function fetchRace(slug: string, url: URL, embedded: Race | null) {
    if (!loadedDraft) return getRace(slug);
    const id = requestId;
    try {
      return await getDraftRace(slug);
    } catch {
      const published = embedded ?? (await getRace(slug));
      if (id === requestId) {
        loadedDraft = false;
        rejectedDraftSlug = slug;
        update({ isDraft: false });
        dropDraftParam(url);
      }
      return published;
    }
  }

  async function sync(slug: string, url: URL, embeddedRace?: Race | null) {
    const embedded = embeddedRace?.id === slug ? embeddedRace : null;
    // A rejected draft stays rejected while the URL still says `?draft=true`;
    // otherwise it would be refetched forever.
    const isDraft =
      url.searchParams.get("draft") === "true" && rejectedDraftSlug !== slug;
    const sameRace = loadedSlug === slug;
    const current = sameRace ? state.race : null;
    if (sameRace && loadedDraft === isDraft) {
      if (!isDraft && embedded && embedded !== current)
        update({ race: embedded });
      return;
    }

    loadedSlug = slug;
    loadedDraft = isDraft;
    const id = ++requestId;
    const race = isDraft ? (current ?? embedded) : (embedded ?? current);
    update({ race, status: race ? "ready" : "loading", isDraft });
    if (!isDraft && embedded) return;

    try {
      const next = await fetchRace(slug, url, embedded);
      if (id === requestId) update({ race: next, status: "ready" });
    } catch (error) {
      if (id !== requestId) return;
      // Keep the copy already on screen when only the refresh failed.
      if (race) update({ isDraft: false });
      else update({ status: isNotFoundError(error) ? "not-found" : "error" });
    }
  }

  return { subscribe, sync };
}

/** A real navigation, not a shallow replace, so `$page.url` agrees afterwards. */
function dropDraftParam(url: URL) {
  const params = new URLSearchParams(url.searchParams);
  params.delete("draft");
  const query = params.toString();
  goto(`${url.pathname}${query ? `?${query}` : ""}${url.hash}`, {
    replaceState: true,
    keepFocus: true,
    noScroll: true,
  }).catch(() => undefined);
}

/**
 * Move focus to the `tabindex="-1"` section a #link points at, so keyboard and
 * screen-reader users land there. Scrolling is left to the browser.
 */
export function focusHashTarget() {
  const id = safeDecode(window.location.hash.slice(1));
  const target = id ? document.getElementById(id) : null;
  if (target?.getAttribute("tabindex") === "-1")
    target.focus({ preventScroll: true });
}
