<script lang="ts">
  /**
   * One warning for a list of people once their terms, or the record itself,
   * are too old to trust. Silent while everything is current.
   */
  import type { PersonRow } from "$lib/officials/pages";
  import {
    formatOfficialDate,
    hasTermEnded,
    isUndatedTermStale,
  } from "$lib/officials/terms";

  export let people: readonly PersonRow[];
  export let asOf: string;
  export let today: string;

  $: ended = people.filter((p) => hasTermEnded(p.termEnd, today)).length;
  $: stale = people.some((p) => isUndatedTermStale(p.termEnd, asOf, today));
</script>

{#if ended > 0}
  <div class="alert-warn" role="note" data-testid="terms-ended">
    {ended === people.length
      ? ended === 1
        ? "The term listed here has"
        : "All the terms listed here have"
      : `${ended.toLocaleString("en-US")} of the ${people.length.toLocaleString("en-US")} terms listed here ${ended === 1 ? "has" : "have"}`}
    ended since we last checked on {formatOfficialDate(asOf)}. Some of these
    offices may have new holders.
  </div>
{:else if stale}
  <div class="alert-warn" role="note" data-testid="terms-undated">
    We last checked these names on {formatOfficialDate(asOf)}, and some have no
    published end date. Some of these offices may have new holders.
  </div>
{/if}
