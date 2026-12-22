<script lang="ts">
  import { onMount } from "svelte";
  import AsOfNotice from "./AsOfNotice.svelte";
  import Breadcrumbs from "./Breadcrumbs.svelte";
  import PeopleGroups from "./PeopleGroups.svelte";
  import PeopleSections from "./PeopleSections.svelte";
  import SectionNav from "./SectionNav.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import type { PlacePageData } from "$lib/officials/pages";
  import { documentLink, statePath } from "$lib/officials/paths";
  import {
    formatOfficialDate,
    phoneHref,
    todayIso,
  } from "$lib/officials/terms";
  import { isExternalUrl } from "$lib/utils/url";

  export let data: PlacePageData;

  // The build date first, so hydration matches; then the reader's real date.
  let clientToday = "";
  onMount(() => {
    clientToday = todayIso();
  });
  $: today = clientToday > data.today ? clientToday : data.today;

  const KINDS: Partial<Record<PlacePageData["kind"], string>> = {
    county: "County officials",
    municipality: "City and town officials",
    school_district: "School district officials",
  };

  $: website = isExternalUrl(data.website) ? data.website.trim() : null;
  $: phone = phoneHref(data.phone);
  $: people = data.sections.flatMap((section) => section.people);
  // Only counties are long enough to need them.
  $: links =
    data.covering.length > 0
      ? [
          ...data.sections
            .filter((section) => section.people.length > 0)
            .map(({ id, heading }) => ({ id, label: heading })),
          { id: "courts", label: "Legislature and courts" },
          { id: "related", label: "Places" },
        ]
      : [];
  $: related = [
    { heading: `Cities and towns in ${data.name}`, places: data.cities },
    { heading: `School districts in ${data.name}`, places: data.schools },
    {
      heading:
        data.kind === "school_district"
          ? "School districts nearby"
          : "Cities and towns nearby",
      places: data.neighbours,
    },
  ].filter((group) => group.places.length > 0);
</script>

<div class="page-container py-4 sm:py-6">
  <Breadcrumbs
    parents={[
      { name: data.stateName, href: statePath(data.code) },
      ...data.counties.slice(0, 1),
    ]}
  />

  <header class="mt-3">
    <p class="eyebrow">{KINDS[data.kind] ?? "Officials"}</p>
    <h1 class="h-page mt-1 wrap-break-word">
      {data.name}, {data.stateName}
    </h1>
    <div
      class="mt-2 flex flex-wrap items-center gap-x-5 text-sm text-content-muted"
    >
      {#if data.population}
        <span>Population {data.population.toLocaleString("en-US")}</span>
      {/if}
      {#if data.counties.length > 1}
        <span>
          Also in {data.counties
            .slice(1)
            .map((county) => county.name)
            .join(", ")}
        </span>
      {/if}
      <span>Checked {formatOfficialDate(data.asOf)}</span>
      {#if phone}
        <a
          href={phone}
          class="inline-flex min-h-11 items-center font-semibold text-primary underline"
        >
          Call {data.phone}
        </a>
      {/if}
      {#if website}
        <a
          href={website}
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex min-h-11 items-center gap-1.5 font-semibold text-primary underline"
        >
          Official website <UiIcon name="external" size="sm" />
        </a>
      {/if}
    </div>
  </header>

  <div class="mt-4"><SectionNav {links} /></div>
  <div class="mt-4"><AsOfNotice {people} asOf={data.asOf} {today} /></div>

  <div class="place-layout">
    <div class="min-w-0 space-y-10">
      <PeopleSections sections={data.sections} {today} />

      {#if data.covering.length > 0}
        <section id="courts" class="anchor" aria-labelledby="covering-heading">
          <h2 id="covering-heading" class="h-section">
            Legislature and courts
          </h2>
          <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
            Their districts include some or all of {data.name}.
          </p>
          <div class="mt-3">
            <PeopleGroups groups={data.covering} {today} openUpTo={8} />
          </div>
        </section>
      {/if}
    </div>

    <aside
      id="related"
      class="anchor min-w-0 space-y-6"
      aria-label="Related places"
    >
      {#each related as group (group.heading)}
        <div class="card p-4">
          <h2 class="text-base font-semibold text-content">{group.heading}</h2>
          <ul class="mt-1">
            {#each group.places as place (place.href)}
              <li>
                <a {...documentLink(place.href)} class="place-link">
                  {place.name}
                </a>
              </li>
            {/each}
          </ul>
        </div>
      {/each}
      <div class="card p-4 text-sm leading-6 text-content-muted">
        <h2 class="text-base font-semibold text-content">
          State and national officials
        </h2>
        <a
          {...documentLink(statePath(data.code))}
          class="inline-flex min-h-11 items-center gap-2 font-semibold text-primary"
        >
          All {data.stateName} officials
          <UiIcon name="arrow-right" size="sm" />
        </a>
        <p>
          Something wrong here?
          <a href="/corrections/" class="text-primary underline">
            Report a correction
          </a>.
        </p>
      </div>
    </aside>
  </div>
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .anchor {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .place-layout {
    @apply mt-6 grid items-start gap-10 lg:grid-cols-[minmax(0,1fr)_19rem];
  }

  .place-link {
    @apply flex min-h-11 items-center rounded-lg px-2 -mx-2 text-sm text-content no-underline wrap-break-word hover:bg-surface-alt hover:text-primary;
  }
</style>
