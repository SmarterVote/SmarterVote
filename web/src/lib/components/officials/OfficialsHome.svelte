<script lang="ts">
  import { onMount, tick } from "svelte";
  import { page } from "$app/stores";
  import { afterNavigate, replaceState } from "$app/navigation";
  import USMap from "$lib/components/USMap.svelte";
  import AsOfNotice from "./AsOfNotice.svelte";
  import NationalRosters from "./NationalRosters.svelte";
  import OfficialsFinder from "./OfficialsFinder.svelte";
  import OfficialsHero from "./OfficialsHero.svelte";
  import OfficialsSearch from "./OfficialsSearch.svelte";
  import PeopleList from "./PeopleList.svelte";
  import type { OfficialsHomeData } from "$lib/officials/pages";
  import { listText } from "$lib/officials/pages";
  import { stateCodeOf } from "$lib/officials/labels";
  import { documentLink, statePath } from "$lib/officials/paths";
  import { formatOfficialDate, todayIso } from "$lib/officials/terms";
  import { debounce } from "$lib/utils/debounce";

  export let data: OfficialsHomeData;

  let query = "";
  let wide = false;
  let shownRoster = "senate";

  // The build date first, so hydration matches; then the reader's real date.
  // The page may be served long after it was built.
  let clientToday = "";
  $: today = clientToday > data.today ? clientToday : data.today;

  onMount(() => {
    clientToday = todayIso();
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
    const state = stateCodeOf(params?.get("state") ?? "");
    if (state) {
      window.location.replace(statePath(state));
      return;
    }
    const target = params?.get("office") ?? to?.url.hash.slice(1) ?? "";
    if (["senate", "governor", "house"].includes(target)) {
      shownRoster = target;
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

  $: everyone = [...data.executives, ...data.senators, ...data.governors];
  $: names = new Set(data.states.map((state) => state.name));
  $: stateColors = Object.fromEntries(
    data.states.map((state) => [
      state.name,
      state.local ? "var(--map-active)" : "var(--state-fill)",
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

<OfficialsHero title="Who represents you?" eyebrow="Elected officials">
  <p class="mt-3 max-w-lg text-lg leading-8 text-content-muted">
    See who holds each office, how to reach them, and what they have said and
    done.
  </p>
  <div class="mt-6"><OfficialsSearch bind:query /></div>
  <OfficialsFinder
    slot="aside"
    localStates={data.states.filter(({ local }) => local).map((s) => s.code)}
  />
</OfficialsHero>

<div class="page-container space-y-14 py-10 sm:py-14">
  <AsOfNotice people={everyone} asOf={data.asOf} {today} />

  <section id="states" class="anchor" aria-labelledby="states-heading">
    <h2 id="states-heading" class="h-section">Browse by state</h2>
    <p class="mt-1 max-w-3xl leading-7 text-content-muted">
      Every state has its governor and members of Congress.
      {#if data.local.states.length > 0}
        <span class="font-semibold text-content">
          {listText(data.local.states)}
        </span>
        {data.local.states.length === 1 ? "also has" : "also have"} state, county,
        city and school officials. More states will follow.
      {/if}
    </p>
    <div
      class="card mt-5 grid items-center gap-8 p-3 sm:p-6 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]"
    >
      <!-- A second way in for wide screens; the list has every link. -->
      <div class="map hidden min-h-[24rem] lg:block">
        {#if wide}
          <USMap
            activeStates={names}
            {stateColors}
            {stateTooltips}
            countsRaces={false}
            on:stateClick={(event) => {
              const code = stateCodeOf(event.detail);
              if (code) window.location.assign(statePath(code));
            }}
          />
        {/if}
      </div>
      <ul class="state-list">
        {#each data.states as state (state.code)}
          <li>
            <a
              {...documentLink(statePath(state.code))}
              class="state-link"
              class:state-link--local={state.local}
            >
              {state.name}{#if state.local}<span class="local">
                  + local
                </span>{/if}
            </a>
          </li>
        {/each}
      </ul>
    </div>
  </section>

  <section aria-labelledby="national-heading">
    <h2 id="national-heading" class="h-section">National leaders</h2>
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
    <div class="mt-8">
      <NationalRosters {data} {today} bind:shown={shownRoster} />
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

  .map {
    --state-fill: var(--color-primary-300);
  }

  :global(.dark) .map {
    --state-fill: var(--color-primary-800);
  }

  .state-list {
    @apply columns-2 gap-x-2 sm:columns-3;
  }

  .state-list li {
    break-inside: avoid;
  }

  .state-link {
    @apply flex min-h-11 items-center rounded-lg px-2 text-sm text-content no-underline hover:bg-surface-alt hover:text-primary lg:pointer-fine:min-h-8;
  }

  .local {
    @apply ml-1.5 text-xs font-normal;
  }

  .state-link--local {
    @apply font-semibold text-teal-800 dark:text-teal-300;
  }
</style>
