<script lang="ts">
  import { onMount } from "svelte";
  import {
    daysUntilElection,
    formatElectionDate,
  } from "$lib/utils/electionDate";

  export let electionDate: string;

  /** Unknown until mount: a prerendered count would be stale. */
  let days: number | null = null;

  onMount(() => {
    const update = () => (days = daysUntilElection(electionDate));
    update();
    const interval = setInterval(update, 60 * 60 * 1000);
    return () => clearInterval(interval);
  });
</script>

<div
  class="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-stroke bg-surface-alt/40 px-4 py-2.5 text-sm"
>
  {#if days !== null}
    <span class="font-bold text-content">
      {#if days > 0}
        {days} day{days === 1 ? "" : "s"} until Election Day
      {:else if days === 0}
        Election Day is today
      {:else}
        Election completed
      {/if}
    </span>
  {/if}
  <span class="text-content-muted">
    {formatElectionDate(electionDate)}
  </span>
</div>
