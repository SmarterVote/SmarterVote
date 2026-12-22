<script lang="ts">
  import { formatPollDate } from "$lib/utils/racePage";

  export let updated: string | null | undefined;

  $: date = formatPollDate(updated, {
    month: "long",
    day: "numeric",
    year: "numeric",
  });
</script>

<div class="alert-info">
  <p class="font-semibold text-content">About this research</p>
  <p class="mt-1">
    Data compiled from public sources and analyzed using AI. Last updated {date ||
      "recently"}. Visit candidate websites for the most current information.
  </p>
</div>
