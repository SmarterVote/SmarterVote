<script lang="ts">
  /**
   * A titled row that opens, for use inside a card. Built on <details>, so it works without
   * JavaScript; a link to its id opens it.
   */
  import { onMount } from "svelte";

  export let id: string;
  export let heading: string;
  /** Shown beside the heading: how many entries are inside. */
  export let count: number | null = null;
  /** Shown under the heading. */
  export let detail = "";
  export let open = false;

  onMount(() => {
    const openTarget = () => {
      if (window.location.hash === `#${id}`) open = true;
    };
    openTarget();
    window.addEventListener("hashchange", openTarget);
    return () => window.removeEventListener("hashchange", openTarget);
  });
</script>

<details {id} class="not-first:border-t not-first:border-stroke" bind:open>
  <summary>
    <span class="min-w-0 flex-1">
      <h3 class="inline text-base font-semibold text-content">{heading}</h3>
      {#if detail}
        <span class="block text-sm text-content-muted">{detail}</span>
      {/if}
    </span>
    {#if count !== null}
      <span class="text-sm text-content-muted">
        {count.toLocaleString("en-US")}
      </span>
    {/if}
    <span class="toggle" aria-hidden="true"></span>
  </summary>
  <div class="px-4 pb-5 pt-2 sm:px-5"><slot /></div>
</details>

<style lang="postcss">
  @reference "../../../app.css";

  details {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  summary {
    @apply flex min-h-14 cursor-pointer list-none items-center gap-3 px-4 py-2 sm:px-5 hover:bg-surface-alt;
  }

  summary:focus-visible {
    outline-offset: -2px;
  }

  summary::-webkit-details-marker {
    display: none;
  }

  .toggle {
    @apply mr-1 h-2.5 w-2.5 shrink-0 rotate-45 border-b-2 border-r-2 border-content-subtle transition-transform duration-200;
  }

  details[open] .toggle {
    @apply -rotate-135;
  }
</style>
