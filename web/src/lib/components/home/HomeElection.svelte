<script lang="ts">
  /** The finished election: how it turned out, and what we wrote before it. */
  import { onMount } from "svelte";
  import InteractiveRaceCompare from "./InteractiveRaceCompare.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import type { PublicRaceResult, Race } from "$lib/types";
  import { calledRaceCount, fetchLiveResults } from "$lib/utils/results";

  export let races: Race[] = [];

  // One read feeds both the called count and the featured comparison. Any
  // failure leaves the count out.
  let results: Map<string, PublicRaceResult> = new Map();
  $: called = calledRaceCount(results);
  onMount(() => {
    void fetchLiveResults().then((loaded) => {
      if (loaded) results = loaded;
    });
  });
</script>

<section
  class="border-t border-stroke bg-surface py-12 sm:py-16"
  aria-labelledby="election-heading"
>
  <div
    class="page-container grid items-start gap-8 lg:grid-cols-[minmax(0,0.6fr)_minmax(0,1.4fr)] lg:gap-14"
  >
    <div>
      <p class="eyebrow">2026 election</p>
      <h2
        id="election-heading"
        class="mt-2 text-3xl font-bold tracking-tight text-content sm:text-4xl"
      >
        See how it turned out
      </h2>
      <p class="mt-4 max-w-md leading-7 text-content-muted">
        {#if called > 0}
          {called.toLocaleString("en-US")}
          {called === 1 ? "race has" : "races have"} been called.
        {/if}
        Our candidate guides stay up as they were before the vote.
      </p>
      <div class="mt-6 flex flex-wrap gap-3">
        <a href="/results/" class="btn-primary">
          See results <UiIcon name="arrow-right" size="sm" />
        </a>
        <a href="/elections/" class="btn-secondary">Candidate guides</a>
      </div>
    </div>
    <div class="min-w-0"><InteractiveRaceCompare {races} {results} /></div>
  </div>
</section>
