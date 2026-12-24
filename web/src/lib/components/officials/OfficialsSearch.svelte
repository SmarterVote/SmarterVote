<script lang="ts">
  /** Plain search over officials of every level and the places they serve. */
  import { getLocalSearchIndex, getSearchIndex } from "$lib/api";
  import PartyTag from "./PartyTag.svelte";
  import {
    mergePeople,
    prepareLocalIndex,
    searchLocal,
  } from "$lib/officials/localSearch";
  import { documentLink } from "$lib/officials/paths";
  import {
    prepareSearchIndex,
    searchFederalOfficials,
    type PreparedSearchIndex,
  } from "$lib/utils/searchIndex";

  /** The text in the box; bind to it to read or set the search. */
  export let query = "";

  const PEOPLE_LIMIT = 12;
  const PLACE_LIMIT = 6;

  let federal: PreparedSearchIndex | null = null;
  let local = prepareLocalIndex(null);
  let failed = false;
  /** Local names arrive last; until then a missing name proves nothing. */
  let settled = false;
  /** Local people did not load, so a missing name proves nothing. */
  let localFailed = false;
  let request: Promise<void> | null = null;

  function load(): Promise<void> {
    request ??= (async () => {
      failed = localFailed = settled = false;
      try {
        const index = await getSearchIndex();
        federal = prepareSearchIndex(index);
        if (index.local)
          try {
            local = prepareLocalIndex(await getLocalSearchIndex());
          } catch {
            localFailed = true;
          }
        settled = true;
      } catch {
        failed = true;
        request = null;
      }
    })();
    return request;
  }

  $: active = query.trim().length > 1;
  $: if (active && typeof window !== "undefined") void load();
  $: found = searchLocal(local, query, PEOPLE_LIMIT);
  $: people =
    active && federal
      ? mergePeople(
          searchFederalOfficials(federal, query, PEOPLE_LIMIT),
          found.people,
          PEOPLE_LIMIT,
        )
      : [];
  $: places = active && federal ? found.places.slice(0, PLACE_LIMIT) : [];
  $: total = people.length + places.length;
  const count = (n: number, one: string, many: string) =>
    n > 0 ? [`${n} ${n === 1 ? one : many}`] : [];
  $: counted = [
    ...(people.length === PEOPLE_LIMIT
      ? [`first ${PEOPLE_LIMIT} officials`]
      : count(people.length, "official", "officials")),
    ...count(places.length, "place", "places"),
  ]
    .join(" and ")
    .replace(/^first/, "Showing the first");
  $: status = !active
    ? ""
    : failed
      ? "Search is unavailable right now. You can still browse by state below."
      : !federal || (total === 0 && !settled)
        ? "Loading…"
        : total === 0
          ? "No officials or places found."
          : counted;
</script>

<div>
  <div role="search" aria-label="Find an official">
    <label for="officials-search" class="text-sm font-semibold text-content">
      Search by name, office or place
    </label>
    <div class="relative mt-2">
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
        class="pointer-events-none absolute left-4 top-1/2 h-5 w-5 -translate-y-1/2 text-content-subtle"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
      >
        <circle cx="11" cy="11" r="7" />
        <path stroke-linecap="round" d="m16 16 4 4" />
      </svg>
      <input
        id="officials-search"
        type="search"
        autocomplete="off"
        bind:value={query}
        on:focus={() => void load()}
        placeholder="Sheriff, Bentonville or a name"
        class="min-h-12 w-full rounded-full border border-stroke bg-surface py-2 pl-12 pr-4 text-base text-content shadow-xs placeholder:text-content-subtle focus:border-primary-500 focus:outline-hidden focus:ring-2 focus:ring-primary-500"
      />
    </div>
  </div>

  <p
    class="text-sm text-content-muted"
    class:mt-4={active}
    role="status"
    aria-live="polite"
    aria-atomic="true"
  >
    {status}
  </p>
  {#if active && localFailed}
    <p class="mt-1 text-sm text-content-muted">
      State and local officials could not be loaded, so they are missing here.
    </p>
  {/if}

  {#if total > 0}
    <div class="mt-3 space-y-5" data-testid="officials-results">
      {#if places.length > 0}
        <section aria-labelledby="officials-found-places">
          <h2 id="officials-found-places" class="result-heading">Places</h2>
          <ul class="result-grid">
            {#each places as place (place.href)}
              <li class="result">
                <a {...documentLink(place.href)} class="result-link">
                  <span class="block font-semibold text-content">
                    {place.name}
                  </span>
                  <span class="block text-xs leading-5 text-content-muted">
                    {place.detail}
                  </span>
                </a>
              </li>
            {/each}
          </ul>
        </section>
      {/if}
      {#if people.length > 0}
        <section aria-labelledby="officials-found-people">
          <h2 id="officials-found-people" class="result-heading">People</h2>
          <ul class="result-grid">
            {#each people as person (person.href)}
              <li class="result">
                <a {...documentLink(person.href)} class="result-link">
                  <span class="flex items-start justify-between gap-2">
                    <span class="font-semibold text-content">
                      {person.name}
                    </span>
                    {#if person.party}<PartyTag party={person.party} />{/if}
                  </span>
                  <span class="block text-xs leading-5 text-content-muted">
                    {person.label}
                  </span>
                </a>
              </li>
            {/each}
          </ul>
        </section>
      {/if}
    </div>
  {/if}
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .result-heading {
    @apply mb-2 text-sm font-semibold text-content-muted;
  }

  .result-grid {
    @apply grid gap-2 sm:grid-cols-2;
  }

  .result {
    @apply min-w-0;
  }

  .result-link {
    @apply block h-full min-h-14 rounded-xl border border-white/25 bg-white/10 px-3 py-2 text-sm no-underline transition-colors duration-200 wrap-break-word hover:border-white/50 hover:bg-white/20;
  }
</style>
