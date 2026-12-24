<script lang="ts">
  /** Parts of a long section, one row each in a single card. */
  import Disclosure from "./Disclosure.svelte";
  import PeopleList from "./PeopleList.svelte";
  import type { PeopleGroup, PersonRow } from "$lib/officials/pages";

  export let groups: readonly PeopleGroup[];
  export let today: string;
  /** Groups with no more people than this start open. */
  export let openUpTo = 0;

  /** Cards for a few people, or when most have a photo; else one line each. */
  const layoutFor = (people: readonly PersonRow[]) =>
    people.length <= 12 ||
    people.filter((person) => person.image).length * 2 > people.length
      ? "grid"
      : "table";
</script>

<div class="card overflow-hidden">
  {#each groups as group (group.id)}
    <Disclosure
      id={group.id}
      heading={group.heading}
      count={group.count}
      detail={group.notes.join(" ")}
      open={group.count <= openUpTo}
    >
      <div class:areas={group.areas.length > 1}>
        {#each group.areas as area (area.name)}
          <div class="area">
            {#if area.name}
              <h4 class="text-sm font-semibold text-content">{area.name}</h4>
              <p class="mb-1 text-sm text-content-muted">{area.detail}</p>
            {/if}
            <PeopleList
              people={area.people}
              {today}
              layout={area.name ? "table" : layoutFor(area.people)}
            />
          </div>
        {/each}
      </div>
    </Disclosure>
  {/each}
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .areas {
    @apply gap-8 md:columns-2 lg:columns-3;
  }

  .areas .area {
    @apply mb-7 break-inside-avoid;
  }

  /* The areas are the columns here. */
  .areas .area :global(.people--table) {
    columns: auto;
  }
</style>
