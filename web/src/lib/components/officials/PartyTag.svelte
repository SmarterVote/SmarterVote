<script lang="ts">
  /** One-letter party badge for dense lists; the full name for everyone else. */
  import { partyAbbr, partyBadgeClass } from "$lib/utils/party";

  export let party: string;
</script>

<span
  class="inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-md px-1 text-xs font-semibold {partyBadgeClass(
    party,
  )}"
  title={party}
>
  <span aria-hidden="true">{partyAbbr(party)}</span>
  <span class="sr-only">{party}</span>
</span>
