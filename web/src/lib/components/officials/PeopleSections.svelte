<script lang="ts">
  /**
   * Sections of officials with their gaps spelled out. A long section starts
   * closed, so a page with a whole legislature is still easy to cross.
   */
  import PeopleList from "./PeopleList.svelte";
  import type { PeopleSection } from "$lib/officials/pages";

  export let sections: readonly PeopleSection[];
  export let today: string;
  /** Sections with more people than this start closed. */
  export let collapseAbove = Infinity;

  // Gaps go together at the end, not between the people we did find.
  $: empty = sections.filter(({ people }) => people.length === 0);

  /** Photos earn their space only when most people have one. */
  const layoutFor = ({ people }: PeopleSection) =>
    people.filter((person) => person.image).length * 2 > people.length
      ? "grid"
      : "table";
</script>

{#each sections.filter(({ people }) => people.length > 0) as section (section.id)}
  <section
    id={section.id}
    class="people-section"
    aria-labelledby="{section.id}-heading"
  >
    <h2 id="{section.id}-heading" class="h-section">{section.heading}</h2>
    {#if section.notes.length > 0}
      <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
        {section.notes.join(" ")}
      </p>
    {/if}
    {#if section.people.length > collapseAbove}
      <details class="mt-3">
        <summary class="show-all">
          Show all {section.people.length} officials
        </summary>
        <div class="mt-3">
          <PeopleList
            people={section.people}
            {today}
            layout={layoutFor(section)}
          />
        </div>
      </details>
    {:else}
      <div class="mt-3">
        <PeopleList
          people={section.people}
          {today}
          layout={layoutFor(section)}
        />
      </div>
    {/if}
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

  .show-all {
    @apply inline-flex min-h-11 cursor-pointer items-center rounded-lg border border-stroke bg-surface px-4 text-sm font-semibold text-content hover:bg-surface-alt;
  }
</style>
