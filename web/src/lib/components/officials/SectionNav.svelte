<script lang="ts">
  /** Jump links to the sections of a long page. */
  export let links: ReadonlyArray<{ id: string; label: string }>;
  export let label = "On this page";
</script>

{#if links.length > 1}
  <nav aria-label={label}>
    <!-- One row to swipe on a phone, where wrapped links would fill the screen. -->
    <ul
      class="-mx-4 flex gap-2 overflow-x-auto px-4 py-1 sm:mx-0 sm:flex-wrap sm:px-0"
    >
      {#each links as link (link.id)}
        <li class="shrink-0">
          <a
            href="#{link.id}"
            class="inline-flex min-h-11 items-center rounded-full border border-stroke bg-surface px-4 text-sm font-medium text-content-muted no-underline transition-colors hover:border-content-muted hover:text-content"
          >
            {link.label}
          </a>
        </li>
      {/each}
    </ul>
  </nav>
{/if}
