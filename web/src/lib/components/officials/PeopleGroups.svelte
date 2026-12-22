<script lang="ts">
  /** Parts of a long section, each opening on its own. */
  import Disclosure from "./Disclosure.svelte";
  import PeopleList from "./PeopleList.svelte";
  import type { PeopleGroup, PersonRow } from "$lib/officials/pages";

  export let groups: readonly PeopleGroup[];
  export let today: string;
  /** Groups with no more people than this start open. */
  export let openUpTo = 0;

  /** Photos earn their space only when most people have one. */
  const layoutFor = (people: readonly PersonRow[]) =>
    people.filter((person) => person.image).length * 2 > people.length
      ? "grid"
      : "table";
</script>

<div class="space-y-3">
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
              <p class="mb-2 text-sm text-content-muted">{area.detail}</p>
            {/if}
            <PeopleList
              people={area.people}
              {today}
              layout={layoutFor(area.people)}
            />
          </div>
        {/each}
      </div>
    </Disclosure>
  {/each}
</div>

<style lang="postcss">
  @reference "../../../app.css";

  /* The card around the group is border enough. */
  .area :global(.people--table) {
    @apply rounded-none border-0 bg-transparent;
  }

  .area :global(.people--table .person) {
    @apply px-1 not-first:border-t;
  }

  .areas {
    @apply gap-6 md:columns-2;
  }

  .areas .area {
    @apply mb-6 break-inside-avoid;
  }
</style>
