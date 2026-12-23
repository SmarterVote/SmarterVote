<script lang="ts">
  /**
   * People in one group, office first. `feature` gives a few top offices a
   * large photo, `grid` is the standard card, `portrait` is a wall of photos,
   * and `table` is one line each, for lists too long for cards.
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
  /** For a number the page already shows once for all of them. */
  export let hidePhone = false;
  export let layout: "feature" | "grid" | "portrait" | "table" = "grid";

  const AVATAR = { feature: 88, grid: 48, portrait: 160, table: 0 };
  $: size = AVATAR[layout];
</script>

<ul class="people people--{layout}">
  {#each people as person (person.slug)}
    {@const phone = hidePhone ? null : phoneHref(person.phone)}
    <li class="person">
      {#if size}
        <CandidateAvatar
          name={person.name}
          imageUrl={person.image}
          {size}
          shape={layout === "grid" ? "circle" : "rounded"}
        />
      {/if}
      <div class="person-text">
        {#if person.role}
          <span class="person-role">{person.role}</span>
        {/if}
        <a
          {...documentLink(officialPath(person.slug))}
          class="person-name focus-visible:outline-none"
        >
          {person.name}
        </a>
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
        {#if phone}
          <a
            href={phone}
            class="person-phone"
            aria-label="Call {person.name}, {person.phone}"
          >
            {person.phone}
          </a>
        {/if}
      </div>
      {#if layout !== "feature" && person.party}
        <span class="party"><PartyTag party={person.party} /></span>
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
    @apply grid gap-3 sm:grid-cols-2 lg:grid-cols-3;
  }

  .people--portrait {
    @apply grid grid-cols-3 gap-x-3 gap-y-5 sm:grid-cols-5 lg:grid-cols-8;
  }

  .people--table {
    @apply gap-x-8 sm:columns-2 lg:columns-3;
  }

  .person {
    @apply relative flex min-w-0 items-center gap-3;
  }

  /* One list on a phone, separate cards where they sit side by side. */
  @media (max-width: 639px) {
    .people--grid {
      @apply gap-0 overflow-hidden rounded-xl border border-stroke bg-surface;
    }
    .people--grid .person {
      @apply px-4 py-2.5 not-first:border-t not-first:border-stroke;
    }
    .people--grid .person-name {
      @apply after:rounded-none;
    }
    .people--grid .person-phone {
      @apply -my-1.5;
    }
  }

  @media (min-width: 640px) {
    .people--grid .person {
      @apply rounded-xl border border-stroke bg-surface p-4 shadow-xs transition-colors duration-200 hover:border-primary-400;
    }
  }

  .people--feature .person {
    @apply rounded-xl border border-stroke bg-surface p-4 shadow-xs transition-colors duration-200 hover:border-primary-400;
  }

  .people--feature .person {
    @apply gap-4;
  }

  .people--portrait .person {
    @apply flex-col items-stretch gap-2;
  }

  .people--portrait :global(.candidate-avatar) {
    @apply aspect-square h-auto w-full;
    object-position: 50% 15%;
  }

  .people--portrait :global(.candidate-avatar--initials) {
    @apply text-2xl;
  }

  /* The party letter sits on the photo's corner. */
  .people--portrait .party {
    @apply absolute right-1.5 top-1.5 flex rounded-md bg-surface;
  }

  .party {
    @apply flex shrink-0;
  }

  .people--table .person {
    @apply min-h-12 break-inside-avoid border-b border-stroke py-1.5;
  }

  .person :global(.candidate-avatar--initials) {
    @apply border-primary-100 bg-primary-50 text-primary-800 dark:border-primary-900 dark:bg-primary-950 dark:text-primary-200;
  }

  .person-text {
    @apply flex min-w-0 flex-1 flex-col wrap-break-word;
  }

  .person-role {
    @apply text-xs leading-5 text-content-muted;
  }

  /* The name is the link; it stretches over the whole card. */
  .person-name {
    @apply text-base font-semibold leading-6 text-content no-underline after:absolute after:inset-0 after:rounded-xl after:content-[''];
  }

  .person:hover .person-name {
    @apply text-primary;
  }

  .person-name:focus-visible::after {
    outline: 2px solid rgb(var(--sv-primary));
    outline-offset: -2px;
  }

  .people--portrait .person-name,
  .people--table .person-name {
    @apply text-sm leading-5;
  }

  .people--feature .person-name {
    @apply text-lg;
  }

  .people--feature .person-role {
    @apply text-sm;
  }

  .person-ended {
    @apply text-xs leading-5 text-amber-800 dark:text-amber-200;
  }

  .person-phone {
    @apply relative z-10 inline-flex min-h-11 items-center self-start text-sm text-primary hover:underline pointer-fine:min-h-6;
  }
</style>
