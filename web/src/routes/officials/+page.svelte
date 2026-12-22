<script lang="ts">
  import OfficialsDirectory from "$lib/components/officials/OfficialsDirectory.svelte";
  import type { PageData } from "./$types";

  export let data: PageData;

  const title = "Elected Officials | Smarter.Vote";
  const description =
    "Look up the President, Vice President, members of Congress and governors: terms, contact details, service history and sources.";
  const url = "https://smarter.vote/officials/";
  const image = "https://smarter.vote/og-image.png";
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
</svelte:head>

<OfficialsDirectory {data} />
