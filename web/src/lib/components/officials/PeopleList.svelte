<script lang="ts">
  /**
   * People in one group. `feature` gives a few top offices a large photo;
   * `grid` is a compact card grid, and `plain` the same without photos;
   * `table` is one line each: name, seat and phone.
   */
  import CandidateAvatar from "$lib/components/CandidateAvatar.svelte";
  import PartyTag from "./PartyTag.svelte";
  import type { PersonRow } from "$lib/officials/pages";
  import { documentLink, officialPath } from "$lib/officials/paths";
  import {
    formatOfficialDate,
    hasTermEnded,
    phoneHref,
  } from "$lib/officials/terms";
  import { partyBadgeClass } from "$lib/utils/party";

  export let people: readonly PersonRow[];
  /** YYYY-MM-DD used to decide whether a listed term is over. */
  export let today: string;
  export let layout: "feature" | "grid" | "plain" | "table" = "grid";

  const AVATAR = { feature: 88, grid: 44, plain: 0, table: 0 };
  $: size = AVATAR[layout];
</script>

<ul class="people people--{layout}">
  {#each people as person (person.slug)}
    {@const phone = phoneHref(person.phone)}
    <li class="person">
      {#if size}
        <CandidateAvatar
          name={person.name}
          imageUrl={person.image}
          {size}
          shape={layout === "feature" ? "rounded" : "circle"}
        />
      {/if}
      <div class="person-text">
        <a
          {...documentLink(officialPath(person.slug))}
          class="person-name focus-visible:outline-none"
        >
          {person.name}
        </a>
        {#if person.role}
          <span class="person-role">{person.role}</span>
        {/if}
        {#if hasTermEnded(person.termEnd, today)}
          <span class="person-ended">
            Term ended {formatOfficialDate(person.termEnd)}
          </span>
        {/if}
        {#if layout === "feature" && person.party}
          <span
            class="mt-2 self-start rounded-full px-2 py-0.5 text-xs font-medium {partyBadgeClass(
              person.party,
            )}"
          >
            {person.party}
          </span>
        {/if}
      </div>
      {#if layout !== "feature" && person.party}
        <PartyTag party={person.party} />
      {/if}
      {#if phone}
        <a
          href={phone}
          class="person-phone"
          aria-label="Call {person.name}, {person.phone}"
        >
          {person.phone}
        </a>
      {/if}
    </li>
  {/each}
</ul>

<style lang="postcss">
  @reference "../../../app.css";

  .people--feature {
    @apply grid gap-4 sm:grid-cols-2 lg:grid-cols-3;
  }

  .people--grid {
    @apply grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4;
  }

  .people--plain {
    @apply grid gap-2 sm:grid-cols-2 xl:grid-cols-3;
  }

  .people--table {
    @apply overflow-hidden rounded-xl border border-stroke bg-surface;
  }

  .person {
    @apply relative flex min-w-0 items-center gap-3 transition-colors duration-200 hover:bg-surface-alt;
  }

  .people--feature .person {
    @apply gap-4 rounded-xl border border-stroke bg-surface p-4 shadow-xs hover:border-primary-300;
  }

  .people--grid .person,
  .people--plain .person {
    @apply min-h-16 rounded-xl border border-stroke bg-surface px-3 py-2 hover:border-primary-300;
  }

  .people--table .person {
    @apply min-h-14 flex-wrap gap-y-0 px-4 py-2 not-first:border-t not-first:border-stroke;
  }

  /* A long name keeps its words whole; the phone number drops below it. */
  .people--table .person-text {
    @apply basis-36;
  }

  .person-text {
    @apply flex min-w-0 flex-1 flex-col wrap-break-word;
  }

  /* The name is the link; it stretches over the whole row. */
  .person-name {
    @apply text-sm font-semibold leading-5 text-content no-underline after:absolute after:inset-0 after:rounded-xl after:content-[''];
  }

  .person-name:focus-visible::after {
    outline: 2px solid rgb(var(--sv-primary));
    outline-offset: -2px;
  }

  .people--feature .person-name {
    @apply text-lg leading-6;
  }

  .person-role {
    @apply text-xs leading-5 text-content-muted;
  }

  .people--feature .person-role {
    @apply text-sm;
  }

  .person-ended {
    @apply text-xs leading-5 text-amber-800 dark:text-amber-200;
  }

  .person-phone {
    @apply relative z-10 inline-flex min-h-11 shrink-0 items-center rounded-lg px-2 -mr-2 text-sm text-primary hover:underline;
  }

  @media (min-width: 640px) {
    .people--table .person-text {
      @apply grid grid-cols-[minmax(0,15rem)_minmax(0,1fr)] items-baseline gap-x-6;
    }
    .people--table .person-role {
      @apply text-sm;
    }
  }
</style>
