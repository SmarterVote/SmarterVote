<script lang="ts">
  /**
   * The dark band at the top of every officials page. `.dark` gives its
   * content the dark theme's colors in both themes; the `aside` slot keeps the
   * reader's own theme, for a card that sits on the band.
   */
  export let title: string;
  export let eyebrow = "";
  export let titleId: string | undefined = undefined;
</script>

<div class="bg-primary-950">
  <div class="page-container hero" class:hero--split={$$slots.aside}>
    <div class="dark band min-w-0 text-content">
      <slot name="before" />
      {#if eyebrow}<p class="eyebrow">{eyebrow}</p>{/if}
      <h1 id={titleId} class="hero-title">{title}</h1>
      <slot />
    </div>
    <slot name="aside" />
  </div>
</div>
<slot name="nav" />

<style lang="postcss">
  @reference "../../../app.css";

  .hero {
    @apply py-6 sm:py-10;
  }

  .hero--split {
    @apply grid items-center gap-6 lg:grid-cols-[1fr_1.05fr] lg:gap-16 lg:py-14;
  }

  /* Search results make the text side tall; keep the card beside the title. */
  .hero--split:has(:global([data-testid="officials-results"])) {
    @apply items-start;
  }

  .hero :global(.eyebrow:not(:first-child)) {
    @apply mt-4;
  }

  .hero-title {
    @apply mt-2 text-3xl font-bold tracking-tight text-content wrap-break-word sm:text-5xl;
  }
</style>
