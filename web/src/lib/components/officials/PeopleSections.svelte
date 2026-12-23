<script lang="ts">
  /** Sections of officials with their gaps spelled out. */
  import PeopleGroups from "./PeopleGroups.svelte";
  import PeopleList from "./PeopleList.svelte";
  import {
    sectionPeople,
    sharedPhone,
    type PeopleSection,
  } from "$lib/officials/pages";
  import { phoneHref } from "$lib/officials/terms";

  export let sections: readonly PeopleSection[];
  export let today: string;

  // Gaps go together at the end, not between the people we did find.
  $: empty = sections.filter((section) => sectionPeople(section).length === 0);
</script>

{#each sections.filter((section) => !empty.includes(section)) as section (section.id)}
  {@const shared = sharedPhone(section.people)}
  <section
    id={section.id}
    class="people-section"
    aria-labelledby="{section.id}-heading"
  >
    <div class="flex flex-wrap items-center justify-between gap-x-6">
      <h2 id="{section.id}-heading" class="h-section">{section.heading}</h2>
      {#if shared}
        <a
          href={phoneHref(shared)}
          class="inline-flex min-h-11 items-center text-sm font-semibold text-primary"
        >
          Call their office: {shared}
        </a>
      {/if}
    </div>
    {#if section.notes.length > 0}
      <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
        {section.notes.join(" ")}
      </p>
    {/if}
    <div class="mt-3">
      {#if section.groups}
        <PeopleGroups groups={section.groups} {today} />
      {:else}
        <PeopleList
          people={section.people}
          hidePhone={shared !== null}
          {today}
          layout={section.id === "leader" ? "feature" : "grid"}
        />
      {/if}
    </div>
  </section>
{/each}

{#if empty.length > 0}
  <section aria-labelledby="not-listed-heading">
    <h2 id="not-listed-heading" class="h-section">Not listed here yet</h2>
    <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
      These offices may exist and have holders we do not show.
    </p>
    <ul class="mt-2 max-w-3xl space-y-1 text-sm leading-6 text-content-muted">
      {#each empty as section (section.id)}
        <li>
          <span class="font-semibold text-content">{section.heading}.</span>
          {section.notes.join(" ")}
        </li>
      {/each}
    </ul>
  </section>
{/if}

<style lang="postcss">
  @reference "../../../app.css";

  .people-section {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }
</style>
