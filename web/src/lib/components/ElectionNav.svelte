<script lang="ts">
  /** Connects the pages about the last election, under the site header. */
  import { ELECTION_LINKS } from "$lib/electionPages";

  export let pathname: string;
</script>

<nav class="border-b border-stroke bg-surface" aria-label="2026 election">
  <div class="page-container flex items-center gap-x-6">
    <p class="hidden shrink-0 text-sm font-semibold text-content sm:block">
      2026 election
    </p>
    <ul class="hide-scrollbar -mx-2 flex min-w-0 overflow-x-auto">
      {#each ELECTION_LINKS as link (link.href)}
        <li class="shrink-0">
          <a
            href={link.href}
            aria-current={pathname.startsWith(link.href) ? "page" : undefined}
            class="election-link"
          >
            {link.label}
          </a>
        </li>
      {/each}
    </ul>
  </div>
</nav>

<style lang="postcss">
  @reference "../../app.css";

  .election-link {
    @apply inline-flex min-h-11 items-center border-b-2 border-transparent px-2 text-sm text-content-muted no-underline hover:text-content sm:px-3;
  }

  .election-link[aria-current] {
    @apply border-primary-600 font-semibold text-content dark:border-primary-400;
  }

  .election-link:focus-visible {
    outline-offset: -2px;
  }
</style>
