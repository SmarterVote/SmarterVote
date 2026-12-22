<script lang="ts">
  /** Title, description, canonical and social tags of a list page. */
  import { SITE_ORIGIN, jsonLdScript } from "$lib/utils/racePage";

  export let title: string;
  export let description: string;
  /** Site path of the page, with its trailing slash. */
  export let path: string;
  export let jsonLd: Record<string, unknown> | null = null;

  $: url = `${SITE_ORIGIN}${path}`;
  const image = `${SITE_ORIGIN}/og-image.png`;
</script>

<svelte:head>
  <title>{title}</title>
  <meta name="description" content={description} />
  <link rel="canonical" href={url} />
  <meta property="og:type" content="website" />
  <meta property="og:site_name" content="Smarter.Vote" />
  <meta property="og:url" content={url} />
  <meta property="og:title" content={title} />
  <meta property="og:description" content={description} />
  <meta property="og:image" content={image} />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:url" content={url} />
  <meta name="twitter:title" content={title} />
  <meta name="twitter:description" content={description} />
  <meta name="twitter:image" content={image} />
  {#if jsonLd}
    <!-- eslint-disable-next-line svelte/no-at-html-tags -->
    {@html jsonLdScript(jsonLd)}
  {/if}
</svelte:head>
