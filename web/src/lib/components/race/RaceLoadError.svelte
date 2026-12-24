<script lang="ts">
  /** What failed to load: "race", "candidate", "comparison". */
  export let subject: string;
  /** Use 2 on a page that already has its own h1. */
  export let level: 1 | 2 = 1;
</script>

<div class="alert-error mx-auto max-w-xl p-6 text-center" role="alert">
  <svelte:element this={`h${level}`} class="text-xl font-semibold">
    We couldn't load this {subject}
  </svelte:element>
  <p class="mt-2">
    Something went wrong while loading the race data. Please check your
    connection and try again.
  </p>
  <slot>
    <button
      type="button"
      class="btn-secondary mt-4"
      on:click={() => window.location.reload()}
    >
      Try again
    </button>
  </slot>
</div>
