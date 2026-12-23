<script lang="ts">
  import UiIcon from "$lib/components/UiIcon.svelte";
</script>

<section
  class="border-t border-stroke bg-primary-700 py-16 text-white sm:py-20 dark:bg-primary-950"
  aria-labelledby="home-support-heading"
>
  <div class="page-container text-center">
    <h2
      id="home-support-heading"
      class="text-3xl font-bold tracking-tight sm:text-4xl"
    >
      Thank you
    </h2>
    <p class="mx-auto mt-4 max-w-2xl text-lg leading-8 text-primary-50">
      Thank you to everyone who used Smarter.Vote this election season. Next, we
      want to research the voting records and public stances of officials now in
      office, and start early on 2028. If Smarter.Vote helped you, please
      consider supporting that work.
    </p>
    <a
      href="/support/"
      class="mt-8 inline-flex min-h-12 items-center gap-2 rounded-lg bg-white px-7 py-3 font-semibold text-primary-800 shadow-xs transition hover:bg-primary-50 focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white"
    >
      Support Smarter.Vote <UiIcon name="arrow-right" />
    </a>
  </div>
</section>
