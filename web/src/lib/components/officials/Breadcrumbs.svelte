<script lang="ts">
  import type { PlaceLink } from "$lib/officials/pages";
  import { OFFICIALS_PATH, documentLink } from "$lib/officials/paths";

  /** Pages between "Officials" and this one. */
  export let parents: readonly PlaceLink[] = [];
</script>

<nav aria-label="Breadcrumb">
  <ol class="flex flex-wrap items-center text-sm text-content-subtle">
    <li><a href={OFFICIALS_PATH} class="crumb -ml-2">Officials</a></li>
    {#each parents as parent (parent.href)}
      <li class="flex items-center">
        <span aria-hidden="true">/</span>
        <a {...documentLink(parent.href)} class="crumb">{parent.name}</a>
      </li>
    {/each}
  </ol>
</nav>

<style lang="postcss">
  @reference "../../../app.css";

  .crumb {
    @apply inline-flex min-h-11 items-center rounded-lg px-2 font-semibold text-primary no-underline hover:underline;
  }
</style>
