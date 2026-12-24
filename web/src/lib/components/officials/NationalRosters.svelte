<script lang="ts">
  /**
   * The Senate, the governors and the House, one at a time. Without
   * JavaScript they follow one another in full.
   */
  import { onMount } from "svelte";
  import PeopleList from "./PeopleList.svelte";
  import type { OfficialsHomeData, PersonRow } from "$lib/officials/pages";
  import { partyBarClass } from "$lib/utils/party";

  export let data: OfficialsHomeData;
  export let today: string;
  /** Id of the roster on show; bind to it to open another. */
  export let shown = "senate";

  const PREVIEW = 16;
  let ready = false;
  onMount(() => (ready = true));
  let all: Record<string, boolean> = {};

  $: rosters = [
    {
      id: "senate",
      tab: "Senate",
      people: data.senators,
      vacant: data.senateVacant,
      more: "senators",
    },
    {
      id: "governor",
      tab: "Governors",
      people: data.governors,
      vacant: 0,
      more: "governors",
    },
  ];
  $: tabs = [
    ...rosters.map(({ id, tab }) => ({ id, tab })),
    { id: "house", tab: "House" },
  ];

  /** Seats by party, most first. */
  function parties(people: readonly PersonRow[]): [string, number][] {
    const counts = new Map<string, number>();
    for (const { party } of people)
      if (party) counts.set(party, (counts.get(party) ?? 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }
</script>

{#if ready}
  <div class="flex gap-2" role="group" aria-label="Choose a group">
    {#each tabs as { id, tab } (id)}
      <button
        type="button"
        class="tab"
        aria-pressed={shown === id}
        on:click={() => (shown = id)}
      >
        {tab}
      </button>
    {/each}
  </div>
{/if}

{#each rosters as roster (roster.id)}
  {@const cut = ready && !all[roster.id] && roster.people.length > PREVIEW}
  <section
    id={roster.id}
    class="roster"
    hidden={ready && shown !== roster.id}
    aria-label={roster.tab}
  >
    <div class="party-bar" aria-hidden="true">
      {#each parties(roster.people) as [party, count] (party)}
        <span class={partyBarClass(party)} style="flex-grow: {count}"></span>
      {/each}
    </div>
    <p class="mb-5 mt-2 text-sm text-content-muted">
      {[
        ...parties(roster.people).map(([party, count]) => `${count} ${party}`),
        ...(roster.vacant > 0 ? [`${roster.vacant} vacant`] : []),
      ].join(" · ")}
    </p>
    <PeopleList
      people={cut ? roster.people.slice(0, PREVIEW) : roster.people}
      {today}
      layout="portrait"
    />
    {#if cut}
      <button
        type="button"
        class="btn-secondary mt-6 w-full"
        on:click={() => (all = { ...all, [roster.id]: true })}
      >
        Show all {roster.people.length}
        {roster.more}
      </button>
    {/if}
  </section>
{/each}

<section
  id="house"
  class="roster"
  hidden={ready && shown !== "house"}
  aria-label="House"
>
  <p class="max-w-2xl leading-7 text-content-muted">
    The House has {data.house.members} members{data.house.vacant > 0
      ? ` and ${data.house.vacant} vacant ${data.house.vacant === 1 ? "seat" : "seats"}`
      : ""}. They are listed by district on
    <a href="#states" class="text-primary underline">each state’s page</a>, or
    <a href="#find" class="text-primary underline">enter your address</a> to see yours.
  </p>
</section>

<style lang="postcss">
  @reference "../../../app.css";

  .roster {
    @apply mt-5;
    scroll-margin-top: calc(var(--site-header-height, 0px) + 5rem);
  }

  .tab {
    @apply min-h-11 rounded-full border border-stroke bg-surface px-5 text-sm font-semibold text-content-muted hover:text-content;
  }

  .tab[aria-pressed="true"] {
    @apply border-content bg-content text-surface;
  }

  .party-bar {
    @apply flex h-2 gap-0.5 overflow-hidden rounded-full;
  }
</style>
