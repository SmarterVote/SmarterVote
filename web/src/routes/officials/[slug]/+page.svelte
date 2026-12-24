<script lang="ts">
  import OfficialProfile from "$lib/components/officials/OfficialProfile.svelte";
  import {
    officialCanonicalUrl,
    officialJsonLd,
    officialMetaDescription,
    officialPageTitle,
  } from "$lib/officials/profile";
  import { candidateShareImage, jsonLdScript } from "$lib/utils/racePage";
  import type { PageData } from "./$types";

  export let data: PageData;

  $: title = officialPageTitle(data.official);
  $: description = officialMetaDescription(data.official, data.asOf);
  $: url = officialCanonicalUrl(data.official.slug);
  $: share = candidateShareImage(data.official);
  $: jsonLd = jsonLdScript(
    officialJsonLd(data.official, data.asOf, data.today),
  );
</script>

<svelte:head>
  <title>{title}</title>
  <meta name="description" content={description} />
  <link rel="canonical" href={url} />
  {#if !data.indexable}
    <meta name="robots" content="noindex" />
  {/if}
  <meta property="og:type" content="profile" />
  <meta property="og:url" content={url} />
  <meta property="og:title" content={title} />
  <meta property="og:description" content={description} />
  <meta property="og:image" content={share.image} />
  <meta name="twitter:card" content={share.card} />
  <meta name="twitter:url" content={url} />
  <meta name="twitter:title" content={title} />
  <meta name="twitter:description" content={description} />
  <meta name="twitter:image" content={share.image} />
  <!-- eslint-disable-next-line svelte/no-at-html-tags -->
  {@html jsonLd}
</svelte:head>

<OfficialProfile {data} />
