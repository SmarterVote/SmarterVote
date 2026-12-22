<script lang="ts">
  import { onMount } from "svelte";
  import AsOfNotice from "./AsOfNotice.svelte";
  import Breadcrumbs from "./Breadcrumbs.svelte";
  import PeopleList from "./PeopleList.svelte";
  import PeopleSections from "./PeopleSections.svelte";
  import SectionNav from "./SectionNav.svelte";
  import YourOfficials from "./YourOfficials.svelte";
  import { houseSeatFor, listText } from "$lib/officials/pages";
  import type {
    PersonRow,
    PlaceTuple,
    StatePageData,
  } from "$lib/officials/pages";
  import { documentLink, placePath } from "$lib/officials/paths";
  import { formatOfficialDate, todayIso } from "$lib/officials/terms";
  import { normalizeDistrictCode } from "$lib/services/electionLookup";
  import { normalizeSearchText } from "$lib/utils/search";

  export let data: StatePageData;

  // The build date first, so hydration matches; then the reader's real date.
  let clientToday = "";
  let ready = false;
  /** From ?district=, set by the address lookup on /officials/. */
  let district: string | null = null;
  onMount(() => {
    clientToday = todayIso();
    ready = true;
    const params = new URLSearchParams(window.location.search);
    district = normalizeDistrictCode(params.get("district") ?? "");
  });
  $: today = clientToday > data.today ? clientToday : data.today;

  $: leaders = [data.governor, ...data.senators].filter(
    (person): person is PersonRow => person !== null,
  );
  $: members = data.house.flatMap((seat) => (seat.person ? [seat.person] : []));
  // The visitor's own members are already at the top of the page.
  $: own = houseSeatFor(data.house, district ?? "")?.person;
  $: others = district ? members.filter((person) => person !== own) : members;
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
  $: sectionLinks = [
    {
      id: "congress",
      label: district || !data.governor ? "Congress" : "Governor and Congress",
    },
    ...data.sections
      .filter(({ people }) => people.length > 0)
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

<div class="page-container py-4 sm:py-6">
  <Breadcrumbs />

  {#if district}
    <YourOfficials {data} {district} {today} />
  {/if}

  <header class="max-w-3xl" class:mt-12={!!district} class:mt-3={!district}>
    <svelte:element this={district ? "h2" : "h1"} class="h-page">
      {district ? `More ${data.name} officials` : `${data.name} officials`}
    </svelte:element>
    <p class="mt-2 text-base text-content-muted">
      {hasLocal
        ? "From Congress down to local offices."
        : `${data.governor ? "Governor and members" : "Members"} of Congress.`}
      Checked {formatOfficialDate(data.asOf)}.
    </p>
  </header>

  <div class="mt-5"><SectionNav links={sectionLinks} /></div>

  <div class="mt-8 space-y-12">
    {#if !district || others.length + vacantSeats.length > 0}
      <section id="congress" class="anchor" aria-labelledby="congress-heading">
        <h2 id="congress-heading" class="h-section mb-3">
          {district || !data.governor ? "Congress" : "Governor and Congress"}
        </h2>
        <div class="space-y-4">
          <AsOfNotice
            people={[...leaders, ...members]}
            asOf={data.asOf}
            {today}
          />
          {#if leaders.length > 0 && !district}
            <PeopleList people={leaders} {today} layout="feature" />
          {/if}
          {#if others.length + vacantSeats.length > 0}
            <h3 class="h-card pt-2">
              {district ? "Other U.S. House members" : "U.S. House"}
            </h3>
            <PeopleList people={others} {today} />
            {#each vacantSeats as seat}
              <p class="text-sm text-content-muted">
                {seat.role}: vacant when we checked.
              </p>
            {/each}
          {/if}
        </div>
      </section>
    {/if}

    <PeopleSections sections={data.sections} {today} collapseAbove={24} />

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
            <details class="card mt-3" open={group.id === "counties"}>
              <summary class="group-summary">
                <h3 class="inline text-base font-semibold text-content">
                  {group.heading}
                </h3>
                <span class="text-sm text-content-muted">
                  {group.places.length}
                </span>
                <span class="group-toggle" aria-hidden="true"></span>
              </summary>
              <div class="border-t border-stroke px-2 pb-3 pt-1">
                {@render placeList(group.places)}
              </div>
            </details>
          {/each}
        {/if}
      </section>
    {/if}

    {#if hasLocal}
      <section id="coverage" class="anchor" aria-labelledby="coverage-heading">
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
      <section
        class="rounded-xl border border-dashed border-stroke px-5 py-5"
        aria-labelledby="gap-heading"
      >
        <h2 id="gap-heading" class="h-card">State and local officials</h2>
        <p class="mt-1 max-w-3xl text-sm leading-6 text-content-muted">
          We have not collected {data.name}’s legislators, judges, county, city
          or school officials yet. That is a gap in our work: those offices
          exist and are not listed here.
        </p>
      </section>
    {/if}

    <p class="text-sm text-content-subtle">
      Something wrong or out of date?
      <a href="/corrections/" class="text-primary underline">
        Report a correction
      </a>.
    </p>
  </div>
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .anchor {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .place-list {
    @apply mt-2 grid grid-cols-2 gap-x-4 md:grid-cols-3 lg:grid-cols-4;
  }

  .place-link {
    @apply flex min-h-11 items-center rounded-lg px-2 text-sm text-content no-underline wrap-break-word hover:bg-surface-alt hover:text-primary;
  }

  .group-summary h3 {
    @apply flex-1;
  }

  .group-summary::-webkit-details-marker {
    display: none;
  }

  .group-toggle {
    @apply mr-1 h-2.5 w-2.5 rotate-45 border-b-2 border-r-2 border-content-subtle transition-transform duration-200;
  }

  details[open] .group-toggle {
    @apply -rotate-135;
  }

  .group-summary {
    @apply flex min-h-14 cursor-pointer list-none items-center gap-3 rounded-xl px-4 hover:bg-surface-alt;
  }

  .coverage-line {
    @apply flex items-baseline justify-between gap-4 border-b border-stroke py-2.5 text-sm;
  }
</style>
