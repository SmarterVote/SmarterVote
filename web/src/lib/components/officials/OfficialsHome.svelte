<script lang="ts">
  import { onMount, tick } from "svelte";
  import { page } from "$app/stores";
  import { afterNavigate, replaceState } from "$app/navigation";
  import AddressForm from "$lib/components/AddressForm.svelte";
  import USMap from "$lib/components/USMap.svelte";
  import AsOfNotice from "./AsOfNotice.svelte";
  import OfficialsSearch from "./OfficialsSearch.svelte";
  import PeopleList from "./PeopleList.svelte";
  import type { OfficialsHomeData, PersonRow } from "$lib/officials/pages";
  import { listText } from "$lib/officials/pages";
  import { allStateNames } from "$lib/officials/labels";
  import { documentLink, statePath } from "$lib/officials/paths";
  import { formatOfficialDate, todayIso } from "$lib/officials/terms";
  import {
    normalizeDistrictCode,
    type ElectionGeography,
  } from "$lib/services/electionLookup";
  import { readSavedBallot } from "$lib/utils/ballotSession";
  import { debounce } from "$lib/utils/debounce";

  export let data: OfficialsHomeData;

  let query = "";
  let lookupError = "";
  let announcement = "";
  /** The state and district from this tab's last address lookup, if any. */
  let lastLookup: { label: string; href: string } | null = null;
  let wide = false;
  let senateOpen = false;
  let governorsOpen = false;

  // The build date first, so hydration matches; then the reader's real date.
  // The page may be served long after it was built.
  let clientToday = "";
  $: today = clientToday > data.today ? clientToday : data.today;

  function codeOf(state: string): string | null {
    const wanted = state.trim().toLowerCase();
    return (
      allStateNames().find(
        ({ code, name }) =>
          code.toLowerCase() === wanted || name.toLowerCase() === wanted,
      )?.code ?? null
    );
  }

  /** The state page picks the visitor's own officials out by district. */
  function yourOfficialsPath(state: string, district: string): string | null {
    const code = codeOf(state);
    const normalized = normalizeDistrictCode(district);
    return code && normalized
      ? `${statePath(code)}?district=${normalized}`
      : null;
  }

  function showOfficials({ state, congressionalDistrict }: ElectionGeography) {
    const href = yourOfficialsPath(state, congressionalDistrict);
    if (href) {
      announcement = `Opening your ${state} officials.`;
      window.location.assign(href);
    } else {
      lookupError = "We could not tell which state that address is in.";
      announcement = "";
    }
  }

  onMount(() => {
    clientToday = todayIso();
    const saved = readSavedBallot();
    const href = saved && yourOfficialsPath(saved.state, saved.district);
    if (saved && href) {
      const number = Number(normalizeDistrictCode(saved.district));
      lastLookup = {
        label: number ? `${saved.state}, District ${number}` : saved.state,
        href,
      };
    }
    const desktop = window.matchMedia?.("(min-width: 1024px)");
    if (!desktop) return;
    const update = () => (wide = desktop.matches);
    update();
    desktop.addEventListener("change", update);
    return () => desktop.removeEventListener("change", update);
  });

  // The page used to be one filtered list. Its links still land somewhere
  // useful: a state goes to its page, an office to its section.
  afterNavigate(async ({ to }) => {
    const params = to?.url.searchParams;
    writeQuery.cancel();
    query = params?.get("q") ?? "";
    const state = codeOf(params?.get("state") ?? "");
    if (state) {
      window.location.replace(statePath(state));
      return;
    }
    const target = params?.get("office") ?? to?.url.hash.slice(1) ?? "";
    if (target === "senate") senateOpen = true;
    if (target === "governor") governorsOpen = true;
    if (params?.get("office")) {
      await tick();
      document.getElementById(target)?.scrollIntoView();
    }
  });

  const writeQuery = debounce((value: string) => {
    const url = new URL(window.location.href);
    if (value) url.searchParams.set("q", value);
    else url.searchParams.delete("q");
    replaceState(url, $page.state);
  }, 300);
  let written = "";
  $: if (query.trim() !== written) {
    written = query.trim();
    if (typeof window !== "undefined") writeQuery(written);
  }

  /** "52 Republican · 46 Democratic · 2 Independent" */
  function partyCounts(people: readonly PersonRow[]): string {
    const counts = new Map<string, number>();
    for (const { party } of people)
      if (party) counts.set(party, (counts.get(party) ?? 0) + 1);
    return [...counts]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([party, count]) => `${count} ${party}`)
      .join(" · ");
  }

  $: rosters = [
    {
      id: "senate",
      heading: "U.S. Senate",
      people: data.senators,
      vacant: data.senateVacant,
      open: senateOpen,
    },
    {
      id: "governor",
      heading: "Governors",
      people: data.governors,
      vacant: 0,
      open: governorsOpen,
    },
  ];
  $: everyone = [...data.executives, ...data.senators, ...data.governors];
  $: names = new Set(data.states.map((state) => state.name));
  $: stateColors = Object.fromEntries(
    data.states.map((state) => [
      state.name,
      state.local ? "var(--map-active)" : "var(--map-count-1)",
    ]),
  );
  $: stateTooltips = Object.fromEntries(
    data.states.map((state) => [
      state.name,
      {
        title: state.name,
        subtitle: state.local
          ? "Congress, state and local officials"
          : "Congress and governor",
      },
    ]),
  );
</script>

<div class="relative isolate">
  <div
    class="pointer-events-none absolute inset-0 -z-10 overflow-hidden opacity-70 dark:opacity-30"
    aria-hidden="true"
  >
    <div
      class="absolute -left-40 top-8 h-96 w-96 rounded-full bg-primary-100 blur-3xl dark:bg-primary-950"
    ></div>
  </div>

  <div
    class="page-container grid items-start gap-6 py-6 sm:py-12 lg:grid-cols-[1fr_1.1fr] lg:grid-rows-[auto_1fr] lg:gap-x-12"
  >
    <header class="max-w-xl lg:pt-4">
      <p class="eyebrow">Elected officials</p>
      <h1 class="h-page mt-2 lg:text-5xl">Who represents you?</h1>
      <p
        class="mt-3 text-base text-content-muted sm:mt-5 sm:text-lg sm:leading-8"
      >
        See who holds each office, how to reach them, and what they have said
        and done.
      </p>
    </header>

    <div
      class="card rounded-2xl p-5 shadow-lg sm:p-8 lg:col-start-2 lg:row-span-2 lg:row-start-1"
      id="find"
    >
      <h2 class="text-xl font-bold tracking-tight text-content sm:text-2xl">
        Find your officials
      </h2>
      <p class="mt-2 text-sm leading-6 text-content-muted">
        Enter your home address to see who represents you in Washington and in
        your state.
      </p>
      <noscript>
        <p class="alert-info mt-4">
          The address lookup needs JavaScript. You can
          <a href="#states" class="text-primary underline">choose your state</a>
          instead.
        </p>
      </noscript>
      <AddressForm
        submitLabel="Show my officials"
        class="mt-4"
        on:start={() => {
          lookupError = "";
          announcement = "Looking up your district…";
        }}
        on:found={(event) => showOfficials(event.detail)}
        on:failed={(event) => {
          lookupError = event.detail;
          announcement = "";
        }}
      />
      <p class="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {announcement}
      </p>
      {#if lookupError}
        <div role="alert" class="alert-warn mt-4">
          <p class="font-semibold">We couldn’t complete the lookup.</p>
          <p class="mt-1">
            {lookupError} Check the full street, city, state and ZIP, or
            <a href="#states" class="underline">choose your state</a>.
          </p>
        </div>
      {/if}
      {#if lastLookup}
        <p class="mt-3 text-sm text-content-muted">
          Your last lookup:
          <a
            {...documentLink(lastLookup.href)}
            class="inline-flex min-h-11 items-center font-semibold text-primary underline"
          >
            {lastLookup.label}
          </a>
        </p>
      {/if}
      <p class="mt-4 text-xs leading-5 text-content-subtle">
        Optional suggestions come directly from Google. Your address goes to the
        U.S. Census Geocoder through our server, which does not save it. Only
        your state and district appear in the page link.
      </p>
    </div>

    <div class="min-w-0"><OfficialsSearch bind:query /></div>
  </div>
</div>

<div class="page-container space-y-12 pb-12">
  <AsOfNotice people={everyone} asOf={data.asOf} {today} />

  <section id="states" aria-labelledby="states-heading">
    <h2 id="states-heading" class="h-section">Browse by state</h2>
    <p class="mt-1 max-w-3xl text-sm leading-6 text-content-muted">
      Every state has its governor and members of Congress.
      {#if data.local.states.length > 0}
        {listText(data.local.states)}
        {data.local.states.length === 1 ? "also has" : "also have"} state, county,
        city and school officials; we have not collected those for other states yet.
      {:else}
        We have not collected state, county and city officials yet.
      {/if}
    </p>
    <div
      class="mt-5 grid items-start gap-8 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]"
    >
      <!-- A second way in for wide screens; the list has every link. -->
      <div class="hidden min-h-[24rem] lg:block">
        {#if wide}
          <USMap
            activeStates={names}
            {stateColors}
            {stateTooltips}
            countsRaces={false}
            on:stateClick={(event) => {
              const code = codeOf(event.detail);
              if (code) window.location.assign(statePath(code));
            }}
          />
        {/if}
      </div>
      <ul class="state-list">
        {#each data.states as state (state.code)}
          <li>
            <a {...documentLink(statePath(state.code))} class="state-link">
              <span class="min-w-0">{state.name}</span>
              {#if state.local}
                <span class="local-mark">+ local</span>
              {/if}
            </a>
          </li>
        {/each}
      </ul>
    </div>
  </section>

  <section aria-labelledby="national-heading">
    <h2 id="national-heading" class="h-section">National offices</h2>
    {#if everyone.length === 0}
      <p class="mt-2 text-content-muted" data-testid="officials-empty">
        The list of officials is not available right now. You can still
        <a href="/elections/" class="text-primary underline">
          browse our election research
        </a>.
      </p>
    {/if}
    <div id="executive" class="anchor mt-4">
      <PeopleList people={data.executives} {today} layout="feature" />
    </div>
    <div class="mt-4 space-y-3">
      {#each rosters as roster (roster.id)}
        <details id={roster.id} class="anchor card" open={roster.open}>
          <summary class="roster-summary">
            <span class="min-w-0 flex-1">
              <h3 class="inline text-base font-semibold text-content">
                {roster.heading}
              </h3>
              <span class="block text-sm text-content-muted">
                {partyCounts(roster.people)}{roster.vacant > 0
                  ? ` · ${roster.vacant} vacant`
                  : ""}
              </span>
            </span>
            <span class="roster-toggle" aria-hidden="true"></span>
          </summary>
          <div class="border-t border-stroke p-3 sm:p-4">
            <PeopleList people={roster.people} {today} />
          </div>
        </details>
      {/each}
      <p id="house" class="anchor card px-4 py-4 text-sm text-content-muted">
        <span class="block text-base font-semibold text-content">
          U.S. House
        </span>
        {data.house.members} members{data.house.vacant > 0
          ? `, ${data.house.vacant} vacant seats`
          : ""}, listed by district on
        <a href="#states" class="text-primary underline">each state’s page</a>.
      </p>
    </div>
  </section>

  <p class="text-sm text-content-subtle">
    National names checked on {formatOfficialDate(data.asOf)}. Something wrong?
    <a href="/corrections/" class="text-primary underline">
      Report a correction
    </a>.
  </p>
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .anchor {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .state-list {
    @apply columns-2 gap-x-4 sm:columns-3;
  }

  .state-list li {
    break-inside: avoid;
  }

  .state-link {
    @apply flex min-h-11 items-center justify-between gap-2 rounded-lg px-2 text-sm font-medium text-content no-underline hover:bg-surface-alt hover:text-primary lg:pointer-fine:min-h-8;
  }

  .local-mark {
    @apply shrink-0 rounded-full bg-teal-100 px-2 py-0.5 text-xs font-semibold text-teal-900 dark:bg-teal-900 dark:text-teal-100;
  }

  .roster-summary {
    @apply flex min-h-16 cursor-pointer list-none items-center gap-3 rounded-xl px-4 py-3 hover:bg-surface-alt;
  }

  .roster-summary::-webkit-details-marker {
    display: none;
  }

  .roster-toggle {
    @apply h-2.5 w-2.5 shrink-0 rotate-45 border-b-2 border-r-2 border-content-subtle transition-transform duration-200;
  }

  details[open] .roster-toggle {
    @apply -rotate-135;
  }
</style>
