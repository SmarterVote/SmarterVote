<script lang="ts">
  import { onMount, tick } from "svelte";
  import AsOfNotice from "./AsOfNotice.svelte";
  import Breadcrumbs from "./Breadcrumbs.svelte";
  import Disclosure from "./Disclosure.svelte";
  import PeopleList from "./PeopleList.svelte";
  import PeopleSections from "./PeopleSections.svelte";
  import SectionNav from "./SectionNav.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import YourOfficials from "./YourOfficials.svelte";
  import { areasFromQuery, type LocalAreas } from "$lib/officials/areas";
  import { listText, sectionPeople } from "$lib/officials/pages";
  import type {
    PersonRow,
    PlaceTuple,
    StatePageData,
  } from "$lib/officials/pages";
  import { documentLink, placePath, statePath } from "$lib/officials/paths";
  import { formatOfficialDate, todayIso } from "$lib/officials/terms";
  import { normalizeDistrictCode } from "$lib/services/electionLookup";
  import { normalizeSearchText } from "$lib/utils/search";

  export let data: StatePageData;

  // The build date first, so hydration matches; then the reader's real date.
  let clientToday = "";
  let ready = false;
  /** From the link the address lookup on /officials/ opens. */
  let district: string | null = null;
  let areas: LocalAreas | null = null;
  onMount(() => {
    clientToday = todayIso();
    ready = true;
    const params = new URLSearchParams(window.location.search);
    district = normalizeDistrictCode(params.get("district") ?? "");
    areas = areasFromQuery(params);
    void tick().then(() =>
      document.documentElement.removeAttribute("data-officials-pending"),
    );
  });
  $: today = clientToday > data.today ? clientToday : data.today;

  $: leaders = [data.governor, ...data.senators].filter(
    (person): person is PersonRow => person !== null,
  );
  $: members = data.house.flatMap((seat) => (seat.person ? [seat.person] : []));
  $: vacantSeats = data.house.filter((seat) => !seat.person);

  // Places --------------------------------------------------------------
  let placeQuery = "";
  $: placeGroups = [
    { id: "counties", heading: "Counties", places: data.counties },
    { id: "cities", heading: "Cities and towns", places: data.cities },
    { id: "schools", heading: "School districts", places: data.schools },
  ].filter((group) => group.places.length > 0);
  // "Counties and cities", until we have school districts too.
  const WORDS: Record<string, [string, string]> = {
    counties: ["counties", "county"],
    cities: ["cities", "city"],
    schools: ["school districts", "school district"],
  };
  $: placesHeading = listText(
    placeGroups.map(({ id }) => WORDS[id][0]),
  ).replace(/^./, (letter) => letter.toUpperCase());
  $: placeWord = listText(placeGroups.map(({ id }) => WORDS[id][1])).replace(
    " and ",
    " or ",
  );
  $: wanted = normalizeSearchText(placeQuery);
  const matches = (name: string, text: string) => {
    const folded = normalizeSearchText(name);
    return folded.startsWith(text) || folded.includes(` ${text}`);
  };
  $: foundGroups = placeGroups
    .map((group) => ({
      ...group,
      places: group.places.filter(([, name]) => matches(name, wanted)),
    }))
    .filter((group) => group.places.length > 0);
  $: foundUncollected = wanted
    ? data.uncollected.filter((name) => matches(name, wanted)).slice(0, 5)
    : [];
  $: foundCount = foundGroups.reduce((n, group) => n + group.places.length, 0);

  $: hasLocal = data.localAsOf !== null;
  $: congressHeading = data.governor ? "Governor and Congress" : "Congress";
  $: sectionLinks = [
    {
      id: "congress",
      label: congressHeading,
    },
    ...data.sections
      .filter((section) => sectionPeople(section).length > 0)
      .map(({ id, heading }) => ({ id, label: heading })),
    ...(placeGroups.length > 0 ? [{ id: "places", label: placesHeading }] : []),
    ...(hasLocal ? [{ id: "coverage", label: "Coverage" }] : []),
  ];
</script>

{#snippet placeList(places: readonly PlaceTuple[])}
  <ul class="place-list">
    {#each places as [slug, name] (slug)}
      <li>
        <a {...documentLink(placePath(data.code, slug))} class="place-link">
          {name}
        </a>
      </li>
    {/each}
  </ul>
{/snippet}

{#snippet gap()}
  <section
    class="rounded-xl border border-dashed border-stroke px-5 py-5"
    aria-labelledby="gap-heading"
  >
    <h2 id="gap-heading" class="h-card">State and local officials</h2>
    <p class="mt-1 max-w-3xl text-sm leading-6 text-content-muted">
      We have not collected {data.name}’s legislators, judges, county, city or
      school officials yet. That is a gap in our work: those offices exist and
      are not listed here.
    </p>
  </section>
{/snippet}

{#snippet correction()}
  <p class="text-sm text-content-subtle">
    Something wrong or out of date?
    <a href="/corrections/" class="text-primary underline">
      Report a correction
    </a>.
  </p>
{/snippet}

<div class="state-page page-container py-4 sm:py-6">
  <Breadcrumbs />

  {#if district}
    <YourOfficials {data} {district} {areas} {today} />
    <div class="mt-10 space-y-8">
      {#if !hasLocal}{@render gap()}{/if}
      <a
        {...documentLink(statePath(data.code))}
        class="inline-flex min-h-11 items-center gap-2 text-sm font-semibold text-primary"
      >
        Browse all {data.name} officials
        <UiIcon name="arrow-right" size="sm" />
      </a>
      {@render correction()}
    </div>
  {:else}
    <header class="mt-3 max-w-3xl">
      <h1 class="h-page">{data.name} officials</h1>
      <p class="mt-2 text-base text-content-muted">
        {hasLocal
          ? "From Congress down to local offices."
          : `${data.governor ? "Governor and members" : "Members"} of Congress.`}
        Checked {formatOfficialDate(data.asOf)}.
      </p>
    </header>

    <div class="mt-5"><SectionNav links={sectionLinks} /></div>

    <div class="mt-8 space-y-12">
      <section id="congress" class="anchor" aria-labelledby="congress-heading">
        <h2 id="congress-heading" class="h-section mb-3">{congressHeading}</h2>
        <div class="space-y-4">
          <AsOfNotice
            people={[...leaders, ...members]}
            asOf={data.asOf}
            {today}
          />
          {#if leaders.length > 0}
            <PeopleList people={leaders} {today} layout="feature" />
          {/if}
          {#if data.house.length > 0}
            <h3 class="h-card pt-2">U.S. House</h3>
            <PeopleList people={members} {today} />
            {#each vacantSeats as seat}
              <p class="text-sm text-content-muted">
                {seat.role}: vacant when we checked.
              </p>
            {/each}
          {/if}
        </div>
      </section>

      <PeopleSections sections={data.sections} {today} />

      {#if placeGroups.length > 0}
        <section id="places" class="anchor" aria-labelledby="places-heading">
          <h2 id="places-heading" class="h-section">{placesHeading}</h2>
          {#if ready}
            <div class="mt-3 max-w-xl">
              <label
                for="place-filter"
                class="text-sm font-semibold text-content"
              >
                Find your {placeWord}
              </label>
              <input
                id="place-filter"
                type="search"
                autocomplete="off"
                bind:value={placeQuery}
                class="mt-2 min-h-12 w-full rounded-lg border border-stroke bg-surface px-4 text-base text-content focus:border-primary-500 focus:outline-hidden focus:ring-2 focus:ring-primary-500"
              />
            </div>
            <p class="sr-only" role="status" aria-live="polite">
              {wanted
                ? `${foundCount} ${foundCount === 1 ? "place" : "places"} found`
                : ""}
            </p>
          {/if}
          {#if wanted}
            {#each foundGroups as group (group.id)}
              <h3 class="h-card mt-6">{group.heading}</h3>
              {@render placeList(group.places)}
            {/each}
            {#each foundUncollected as name}
              <p class="mt-3 text-sm text-content-muted">
                {name}: we know this place but have not found its officials yet.
              </p>
            {/each}
            {#if foundCount + foundUncollected.length === 0}
              <p class="mt-4 text-sm text-content-muted">
                No place in our {data.name} list matches “{placeQuery.trim()}”.
              </p>
            {/if}
          {:else}
            {#each placeGroups as group (group.id)}
              <div class="mt-3">
                <Disclosure
                  id={group.id}
                  heading={group.heading}
                  count={group.places.length}
                >
                  {@render placeList(group.places)}
                </Disclosure>
              </div>
            {/each}
          {/if}
        </section>
      {/if}

      {#if hasLocal}
        <section
          id="coverage"
          class="anchor"
          aria-labelledby="coverage-heading"
        >
          <h2 id="coverage-heading" class="h-section">How complete this is</h2>
          <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
            Local governments publish their officials unevenly. This is how much
            we had found by {formatOfficialDate(data.localAsOf)}. An office not
            shown here may still exist.
          </p>
          {#if data.coverage.length > 0}
            <dl class="card mt-4 grid gap-x-8 px-4 py-2 sm:grid-cols-2 sm:px-6">
              {#each data.coverage as line (line.label)}
                <div class="coverage-line">
                  <dt class="font-medium text-content">{line.label}</dt>
                  <dd class="text-right text-content-muted">{line.text}</dd>
                </div>
              {/each}
            </dl>
          {/if}
        </section>
      {:else}
        {@render gap()}
      {/if}

      {@render correction()}
    </div>
  {/if}
</div>

<style lang="postcss">
  @reference "../../../app.css";

  /* Set in app.html; the page shows itself if the script never runs. */
  :global(html[data-officials-pending]) .state-page {
    animation: wait-for-script 4s step-end;
  }

  @keyframes wait-for-script {
    from {
      visibility: hidden;
    }
  }

  .anchor {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .place-list {
    @apply grid grid-cols-2 gap-x-4 md:grid-cols-3 lg:grid-cols-4;
  }

  .place-link {
    @apply flex min-h-11 items-center rounded-lg px-2 text-sm text-content no-underline wrap-break-word hover:bg-surface-alt hover:text-primary;
  }

  .coverage-line {
    @apply flex items-baseline justify-between gap-4 border-b border-stroke py-2.5 text-sm;
  }
</style>
