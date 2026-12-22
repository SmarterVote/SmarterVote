<script lang="ts">
  /** Jump links to the sections of a long page, in a row across it. */
  export let links: ReadonlyArray<{ id: string; label: string }>;
  export let label = "On this page";
</script>

{#if links.length > 1}
  <nav aria-label={label} class="border-b border-stroke bg-surface">
    <!-- One row to swipe on a phone, where wrapped links would fill the screen. -->
    <ul class="page-container hide-scrollbar flex gap-x-6 overflow-x-auto">
      {#each links as link (link.id)}
        <li class="shrink-0">
          <a href="#{link.id}" class="section-link">{link.label}</a>
        </li>
      {/each}
    </ul>
  </nav>
{/if}

<style lang="postcss">
  @reference "../../../app.css";

  .section-link {
    @apply inline-flex min-h-12 items-center text-sm font-medium text-content-muted no-underline hover:text-primary;
  }

  .section-link:focus-visible {
    outline-offset: -2px;
  }
</style>
