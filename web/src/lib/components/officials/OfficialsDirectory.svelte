<script lang="ts">
  import { onMount } from "svelte";
  import { page } from "$app/stores";
  import { afterNavigate, replaceState } from "$app/navigation";
  import OfficialCard from "./OfficialCard.svelte";
  import type { OfficialsDirectoryData } from "$lib/officials/directory";
  import {
    OFFICE_GROUPS,
    buildSearchIndex,
    filterCards,
    filterVacancies,
    groupByState,
    vacancyLabel,
    type OfficeFilter,
  } from "$lib/officials/directory";
  import { allStateNames, officialStateName } from "$lib/officials/labels";
  import {
    formatOfficialDate,
    hasTermEnded,
    todayIso,
  } from "$lib/officials/terms";
  import { debounce } from "$lib/utils/debounce";

  export let data: OfficialsDirectoryData;

  let office: OfficeFilter | null = null;
  let stateCode: string | null = null;
  let party: string | null = null;
  // `query` tracks the box; the list filters on `debouncedQuery` so rendering
  // never blocks typing.
  let query = "";
  let debouncedQuery = "";

  // The build date first, so hydration matches; then the reader's real date.
  // The page may be served long after it was built.
  let clientToday = "";
  onMount(() => {
    clientToday = todayIso();
  });
  $: today = clientToday > data.today ? clientToday : data.today;

  $: cards = data.cards;
  $: index = buildSearchIndex(cards);
  $: filters = { query: debouncedQuery, office, state: stateCode, party };
  $: visible = filterCards(cards, index, filters);
  $: vacant = filterVacancies(data.vacancies, filters);
  $: hasFilters = !!(office || stateCode || party || debouncedQuery.trim());
  // A House list narrowed to a few people is shown, not tucked away by state.
  $: openStates = !!(stateCode || party || debouncedQuery.trim());

  $: groups = OFFICE_GROUPS.map((group) => ({
    ...group,
    cards: visible.filter((card) => group.offices.includes(card.office)),
    vacancies: vacant.filter((seat) => group.offices.includes(seat.office)),
  })).filter((group) => group.cards.length > 0 || group.vacancies.length > 0);

  $: stateOptions = [...new Set(cards.map((card) => card.state))]
    .filter((code): code is string => !!code)
    .map((code) => ({ code, name: officialStateName(code) ?? code }))
    .sort((a, b) => a.name.localeCompare(b.name));
  $: partyOptions = [...new Set(cards.map((card) => card.party))].sort();

  $: endedCount = cards.filter((card) =>
    hasTermEnded(card.termEnd, today),
  ).length;

  $: announcement = hasFilters
    ? `${visible.length} ${visible.length === 1 ? "official" : "officials"} found`
    : `${cards.length} officials`;

  function stateFromParam(value: string | null): string | null {
    const wanted = value?.trim().toLowerCase();
    if (!wanted) return null;
    return (
      allStateNames().find(
        ({ code, name }) =>
          code.toLowerCase() === wanted || name.toLowerCase() === wanted,
      )?.code ?? null
    );
  }

  // Adopt the query string on real navigations only; typing writes it
  // shallowly, so it never echoes back into the box.
  afterNavigate(({ to }) => {
    const params = to?.url.searchParams;
    stateCode = stateFromParam(params?.get("state") ?? null);
    const officeParam = params?.get("office");
    office =
      OFFICE_GROUPS.find((group) => group.id === officeParam)?.id ?? null;
    const partyParam = params?.get("party")?.toLowerCase();
    party =
      partyOptions.find((option) => option.toLowerCase() === partyParam) ??
      null;
    applySearch.cancel();
    query = debouncedQuery = params?.get("q") ?? "";
  });

  function writeUrl() {
    const url = new URL(window.location.href);
    const values = {
      q: debouncedQuery,
      office,
      state: officialStateName(stateCode),
      party,
    };
    for (const [key, value] of Object.entries(values)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    replaceState(url, $page.state);
  }

  const applySearch = debounce((value: string) => {
    debouncedQuery = value;
    writeUrl();
  }, 150);

  function clearFilters() {
    applySearch.cancel();
    office = stateCode = party = null;
    query = debouncedQuery = "";
    writeUrl();
  }

  function setOffice(next: OfficeFilter | null) {
    office = next;
    writeUrl();
  }

  function setState(next: string | null) {
    stateCode = next;
    writeUrl();
  }

  function setParty(next: string | null) {
    party = next;
    writeUrl();
  }
</script>

<div class="page-container py-8 sm:py-10">
  <header class="mb-8 max-w-3xl">
    <h1 class="h-page mb-3">Elected officials.</h1>
    <p class="text-base text-content-muted sm:text-lg">
      The President, Vice President, members of Congress and governors in office
      as of {formatOfficialDate(data.asOf)}.
    </p>
  </header>

  {#if cards.length === 0}
    <div class="py-16 text-center" data-testid="officials-empty">
      <p class="text-lg font-medium text-content">
        The list of officials is not available right now
      </p>
      <p class="mt-1 text-sm text-content-subtle">
        You can still
        <a href="/elections/" class="text-primary underline underline-offset-2">
          browse our election research
        </a>.
      </p>
    </div>
  {:else}
    {#if endedCount > 0}
      <div class="alert-warn mb-6" role="note" data-testid="terms-ended">
        {endedCount === 1
          ? "The listed term of 1 official has"
          : `The listed terms of ${endedCount} officials have`}
        ended since this list was compiled. It may be out of date.
      </div>
    {/if}

    <noscript>
      <p class="alert-info mb-6">
        Search and filters need JavaScript. Everyone is listed below: jump to
        {#each OFFICE_GROUPS as group, i (group.id)}
          {i > 0 ? " · " : ""}<a
            href="#{group.id}"
            class="text-primary underline"
          >
            {group.heading}
          </a>
        {/each}
      </p>
    </noscript>

    <div class="mb-6 space-y-4" role="search" aria-label="Find an official">
      <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div class="sm:col-span-2">
          <label for="officials-search" class="filter-label">Name</label>
          <input
            id="officials-search"
            type="search"
            autocomplete="off"
            bind:value={query}
            on:input={() => applySearch(query.trim())}
            placeholder="Search by name, office or state"
            class="filter-control placeholder-content-subtle"
          />
        </div>
        <div>
          <label for="officials-state" class="filter-label">State</label>
          <select
            id="officials-state"
            value={stateCode ?? ""}
            on:change={(e) => setState(e.currentTarget.value || null)}
            class="filter-control"
          >
            <option value="">All states and territories</option>
            {#each stateOptions as option (option.code)}
              <option value={option.code}>{option.name}</option>
            {/each}
          </select>
        </div>
        <div>
          <label for="officials-party" class="filter-label">Party</label>
          <select
            id="officials-party"
            value={party ?? ""}
            on:change={(e) => setParty(e.currentTarget.value || null)}
            class="filter-control"
          >
            <option value="">All parties</option>
            {#each partyOptions as option (option)}
              <option value={option}>{option}</option>
            {/each}
          </select>
        </div>
      </div>

      <div
        class="flex flex-wrap items-center gap-2"
        role="group"
        aria-label="Filter officials by office"
      >
        {#each OFFICE_GROUPS as group (group.id)}
          <button
            type="button"
            aria-pressed={office === group.id}
            on:click={() => setOffice(office === group.id ? null : group.id)}
            class="min-h-11 rounded-full border px-4 py-2 text-sm font-medium transition-colors
              {office === group.id
              ? 'border-content bg-content text-surface'
              : 'border-stroke bg-surface text-content-muted hover:border-content-muted hover:text-content'}"
          >
            {group.filterLabel}
          </button>
        {/each}
      </div>
    </div>

    <div class="mb-6 flex min-h-11 flex-wrap items-center gap-x-3 text-sm">
      <!-- Announced by the live region below, so hidden here. -->
      <p class="text-content-muted" aria-hidden="true">{announcement}</p>
      {#if hasFilters}
        <button
          type="button"
          class="min-h-11 text-content-muted underline underline-offset-2 hover:text-content"
          on:click={clearFilters}
        >
          Clear filters
        </button>
      {/if}
    </div>
    <p class="sr-only" role="status" aria-live="polite" aria-atomic="true">
      {announcement}
    </p>

    {#if groups.length === 0}
      <div class="py-16 text-center" data-testid="officials-no-match">
        <p class="text-lg font-medium text-content">No officials found</p>
        <p class="mt-1 text-sm text-content-subtle">
          Nobody on this list matches those filters.
        </p>
        <button type="button" class="btn-ghost mt-3" on:click={clearFilters}>
          Clear all filters
        </button>
      </div>
    {/if}

    <div class="space-y-10">
      {#each groups as group (group.id)}
        <section
          id={group.id}
          class="group-section"
          aria-labelledby="{group.id}-heading"
        >
          <h2 id="{group.id}-heading" class="h-section mb-4">
            {group.heading}
            <span class="text-base font-normal text-content-subtle">
              {group.cards.length}
            </span>
          </h2>

          {#if group.id === "house"}
            {#if !openStates}
              <p class="mb-3 text-sm text-content-muted">
                Choose a state to see its members.
              </p>
            {/if}
            <div class="space-y-2">
              {#each groupByState(group.cards, group.vacancies) as state (state.state)}
                <details class="card" open={openStates}>
                  <summary class="state-summary">
                    <h3 class="text-sm font-semibold text-content">
                      {state.name}
                    </h3>
                    <span class="text-sm text-content-subtle">
                      {state.cards.length}
                      {state.cards.length === 1 ? "member" : "members"}{state
                        .vacancies.length > 0
                        ? `, ${state.vacancies.length} vacant`
                        : ""}
                    </span>
                  </summary>
                  <div class="border-t border-stroke p-3">
                    <ul class="card-grid">
                      {#each state.cards as card (card.slug)}
                        <li><OfficialCard {card} {today} /></li>
                      {/each}
                    </ul>
                    {#each state.vacancies as seat}
                      <p class="vacancy">Vacant: {vacancyLabel(seat)}</p>
                    {/each}
                  </div>
                </details>
              {/each}
            </div>
          {:else}
            <ul class="card-grid">
              {#each group.cards as card (card.slug)}
                <li><OfficialCard {card} {today} /></li>
              {/each}
            </ul>
            {#each group.vacancies as seat}
              <p class="vacancy">Vacant: {vacancyLabel(seat)}</p>
            {/each}
          {/if}
        </section>
      {/each}
    </div>

    <p class="mt-10 text-sm text-content-subtle">
      {data.vacancies.length === 0
        ? "Our sources listed no vacant seats"
        : data.vacancies.length === 1
          ? "Our sources listed 1 vacant seat"
          : `Our sources listed ${data.vacancies.length} vacant seats`}
      on {formatOfficialDate(data.asOf)}. Something wrong?
      <a href="/corrections/" class="text-primary underline hover:no-underline">
        Report a correction
      </a>.
    </p>
  {/if}
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .filter-label {
    @apply mb-1 block text-xs font-semibold text-content-subtle;
  }

  .filter-control {
    @apply block min-h-11 w-full rounded-lg border border-stroke bg-surface px-3 py-2 text-base text-content focus:border-primary-500 focus:outline-hidden focus:ring-2 focus:ring-primary-500 sm:text-sm;
  }

  .group-section {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .card-grid {
    @apply grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4;
  }

  .state-summary {
    @apply flex min-h-11 cursor-pointer items-center justify-between gap-3 rounded-xl px-4 py-2 hover:bg-surface-alt;
  }

  .vacancy {
    @apply mt-3 text-sm text-content-muted;
  }
</style>
