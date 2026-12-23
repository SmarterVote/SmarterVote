<script lang="ts">
  /** Address lookup that opens the visitor's own officials. */
  import { onMount } from "svelte";
  import AddressForm from "$lib/components/AddressForm.svelte";
  import { areasQuery, type LocalAreas } from "$lib/officials/areas";
  import { stateCodeOf } from "$lib/officials/labels";
  import { documentLink, statePath } from "$lib/officials/paths";
  import {
    normalizeDistrictCode,
    type ElectionGeography,
  } from "$lib/services/electionLookup";
  import { readSavedBallot } from "$lib/utils/ballotSession";

  /** Codes of the states where we have local officials. */
  export let localStates: readonly string[];
  /** Where a visitor without an address can choose a state. */
  export let statesHref = "#states";

  let lookupError = "";
  let announcement = "";
  /** The state and district from this tab's last address lookup, if any. */
  let lastLookup: { label: string; href: string } | null = null;

  /** The state page picks the visitor's own officials out by district. */
  function yourOfficialsPath(
    state: string,
    district: string,
    areas?: LocalAreas,
  ): string | null {
    const code = stateCodeOf(state);
    const normalized = normalizeDistrictCode(district);
    if (!code || !normalized) return null;
    // Smaller areas are of no use where we have no local officials.
    const local = localStates.includes(code);
    return `${statePath(code)}?${areasQuery(normalized, local ? areas : null)}`;
  }

  function showOfficials({
    state,
    congressionalDistrict,
    areas,
  }: ElectionGeography) {
    const href = yourOfficialsPath(state, congressionalDistrict, areas);
    if (href) {
      announcement = `Opening your ${state} officials.`;
      window.location.assign(href);
    } else {
      lookupError = "We could not tell which state that address is in.";
      announcement = "";
    }
  }

  onMount(() => {
    const saved = readSavedBallot();
    const href = saved && yourOfficialsPath(saved.state, saved.district);
    if (saved && href) {
      const number = Number(normalizeDistrictCode(saved.district));
      lastLookup = {
        label: number ? `${saved.state}, District ${number}` : saved.state,
        href,
      };
    }
  });
</script>

<section
  class="rounded-2xl border border-stroke bg-surface p-5 shadow-xl sm:p-8"
  aria-labelledby="find-heading"
  id="find"
>
  <h2
    id="find-heading"
    class="text-xl font-bold tracking-tight text-content sm:text-2xl"
  >
    Find your officials
  </h2>
  <noscript>
    <p class="alert-info mt-4">
      The address lookup needs JavaScript. You can
      <a href={statesHref} class="text-primary underline">choose your state</a>
      instead.
    </p>
  </noscript>
  <AddressForm
    submitLabel="Show my officials"
    class="mt-4"
    on:start={() => {
      lookupError = "";
      announcement = "Looking up your district…";
    }}
    on:found={(event) => showOfficials(event.detail)}
    on:failed={(event) => {
      lookupError = event.detail;
      announcement = "";
    }}
  />
  <p class="sr-only" role="status" aria-live="polite" aria-atomic="true">
    {announcement}
  </p>
  {#if lookupError}
    <div role="alert" class="alert-warn mt-4">
      <p class="font-semibold">We couldn’t complete the lookup.</p>
      <p class="mt-1">
        {lookupError} Check the full street, city, state and ZIP, or
        <a href={statesHref} class="underline">choose your state</a>.
      </p>
    </div>
  {/if}
  {#if lastLookup}
    <p class="mt-3 text-sm text-content-muted">
      Your last lookup:
      <a
        {...documentLink(lastLookup.href)}
        class="inline-flex min-h-11 items-center font-semibold text-primary underline"
      >
        {lastLookup.label}
      </a>
    </p>
  {/if}
  <p class="mt-4 text-xs leading-5 text-content-subtle">
    We don’t save your address. It goes to the U.S. Census Geocoder through our
    server, and suggestions as you type come from Google. The link to your
    results names your districts and places, never your address.
  </p>
</section>
