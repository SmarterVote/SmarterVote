<script lang="ts">
  import HomeElection from "$lib/components/home/HomeElection.svelte";
  import HomeSupportCallout from "$lib/components/home/HomeSupportCallout.svelte";
  import HowItWorks from "$lib/components/home/HowItWorks.svelte";
  import TrustPrinciples from "$lib/components/home/TrustPrinciples.svelte";
  import OfficialsFinder from "$lib/components/officials/OfficialsFinder.svelte";
  import OfficialsHero from "$lib/components/officials/OfficialsHero.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import { OFFICIALS_PATH } from "$lib/officials/paths";
  import { jsonLdScript } from "$lib/utils/racePage";
  import type { PageData } from "./$types";
  export let data: PageData;

  // Site-level structured data belongs on the home page only, not on every
  // page of the site.
  const websiteJsonLd = jsonLdScript({
    "@context": "https://schema.org",
    "@type": "WebSite",
    name: "Smarter.Vote",
    url: "https://smarter.vote/",
    description:
      "Sourced, nonpartisan research on elected officials and candidates, using publicly available sources",
  });
</script>

<svelte:head>
  <title>Smarter.Vote | Who represents you?</title>
  <meta
    name="description"
    content="Enter your address to see who represents you, how to reach them, and what they have said and done. Sourced and nonpartisan."
  />
  <link rel="canonical" href="https://smarter.vote/" />
  <meta property="og:type" content="website" />
  <meta property="og:url" content="https://smarter.vote/" />
  <meta property="og:title" content="Smarter.Vote | Who represents you?" />
  <meta
    property="og:description"
    content="See who represents you, how to reach them, and what they have said and done. Sourced and nonpartisan."
  />
  <meta property="og:image" content="https://smarter.vote/og-image.png" />
  <meta property="og:site_name" content="Smarter.Vote" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="Smarter.Vote | Who represents you?" />
  <meta
    name="twitter:description"
    content="See who represents you, how to reach them, and what they have said and done. Sourced and nonpartisan."
  />
  <meta name="twitter:image" content="https://smarter.vote/og-image.png" />
  <!-- eslint-disable-next-line svelte/no-at-html-tags -->
  {@html websiteJsonLd}
</svelte:head>

<!-- -mb cancels the footer's top margin here so the closing band meets the
     footer with no strip of page background between them. -->
<div class="-mb-12 overflow-hidden sm:-mb-16">
  <OfficialsHero title="Who represents you?">
    <p class="mt-4 max-w-lg text-lg leading-8 text-content-muted">
      The election is over. Now see who holds each office, how to reach them,
      and what they have said and done.
    </p>
    <a
      href={OFFICIALS_PATH}
      class="mt-4 inline-flex min-h-11 items-center gap-2 font-semibold text-primary"
    >
      Search by name or browse by state
      <UiIcon name="arrow-right" size="sm" />
    </a>
    <OfficialsFinder
      slot="aside"
      localStates={data.officials.localStates}
      statesHref="{OFFICIALS_PATH}#states"
    />
  </OfficialsHero>

  <section
    class="page-container py-12 sm:py-16"
    aria-labelledby="browse-heading"
  >
    <h2 id="browse-heading" class="h-section">Browse officials</h2>
    <ul class="mt-5 grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
      {#each data.officials.groups as group (group.href)}
        <li>
          <a
            href={group.href}
            class="group flex h-full flex-col rounded-xl border border-stroke bg-surface p-4 no-underline shadow-xs transition-colors hover:border-primary-400 sm:p-5"
          >
            <span class="text-2xl font-bold tabular-nums text-primary">
              {group.count.toLocaleString("en-US")}
            </span>
            <span class="mt-1 font-semibold text-content">{group.name}</span>
            <span class="mt-1 text-sm leading-5 text-content-muted">
              {group.detail}
            </span>
          </a>
        </li>
      {/each}
    </ul>
  </section>

  <HomeElection races={data.gradeARaces} />
  <TrustPrinciples />
  <HowItWorks />
  <HomeSupportCallout />
</div>
