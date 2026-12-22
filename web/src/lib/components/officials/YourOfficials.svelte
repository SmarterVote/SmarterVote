<script lang="ts">
  /**
   * The visitor's own officials, from the President down, for the district
   * their address lookup found. The lookup knows a state and a congressional
   * district and nothing smaller, so lower levels say so instead of guessing.
   */
  import PeopleList from "./PeopleList.svelte";
  import {
    houseSeatFor,
    type PersonRow,
    type StatePageData,
  } from "$lib/officials/pages";
  import { OFFICIALS_PATH } from "$lib/officials/paths";
  import { ordinal } from "$lib/officials/labels";

  export let data: StatePageData;
  /** Two digits, "00" for an at-large seat. */
  export let district: string;
  export let today: string;

  $: seat = houseSeatFor(data.house, district);
  $: congress = [...data.senators, ...(seat?.person ? [seat.person] : [])].map(
    (person): PersonRow =>
      person === seat?.person
        ? { ...person, role: `${houseTitle(person.role)}` }
        : person,
  );
  $: statewide = data.sections.find(({ id }) => id === "statewide")?.people;
  $: number = Number(district);
  $: hasPlaces =
    data.counties.length + data.cities.length + data.schools.length > 0;

  function houseTitle(role: string): string {
    return / District$|^At-large/.test(role)
      ? `U.S. Representative, ${role}`
      : role;
  }
</script>

<section aria-labelledby="your-officials" data-testid="your-officials">
  <p class="eyebrow mt-3">
    {data.name}{number ? `, ${ordinal(number)} Congressional District` : ""}
  </p>
  <h1 id="your-officials" class="h-page mt-1">Your officials</h1>
  <p class="mt-2 text-sm text-content-muted">
    <a
      href={OFFICIALS_PATH}
      class="inline-flex min-h-11 items-center text-primary underline"
    >
      Look up another address
    </a>
  </p>

  <ol
    class="mt-4 space-y-8 border-l-2 border-primary-200 pl-4 sm:pl-6 dark:border-primary-900"
  >
    <li>
      <h2 class="level">President and Vice President</h2>
      <PeopleList people={data.national} {today} />
    </li>
    <li>
      <h2 class="level">Your members of Congress</h2>
      <PeopleList people={congress} {today} layout="feature" />
      {#if !seat}
        <p class="note">We have no House member on file for this district.</p>
      {:else if !seat.person}
        <p class="note">Your U.S. House seat was vacant when we checked.</p>
      {/if}
      {#if number}
        <p class="note">
          Some states drew new districts for the 2026 election. If yours did,
          <a
            href="https://www.house.gov/representatives/find-your-representative"
            target="_blank"
            rel="noopener noreferrer"
            class="text-primary underline"
          >
            confirm your member at House.gov
          </a>.
        </p>
      {/if}
    </li>
    {#if data.governor || statewide?.length}
      <li>
        <h2 class="level">Statewide</h2>
        {#if data.governor}
          <PeopleList people={[data.governor, ...(statewide ?? [])]} {today} />
        {/if}
      </li>
    {/if}
    <li>
      <h2 class="level">State legislature, county, city and schools</h2>
      <p class="max-w-3xl text-sm leading-6 text-content-muted">
        Our lookup finds your congressional district but not these smaller
        areas, so we can’t say which of them are yours.
        {#if hasPlaces}
          <a href="#places" class="text-primary underline">
            Choose your place from the list
          </a>
          to see who serves there.
        {:else}
          We have not collected these officials for {data.name} yet.
        {/if}
      </p>
    </li>
  </ol>
</section>

<style lang="postcss">
  @reference "../../../app.css";

  .level {
    @apply mb-3 text-lg font-semibold text-content;
  }

  .note {
    @apply mt-3 text-sm leading-6 text-content-muted;
  }
</style>
