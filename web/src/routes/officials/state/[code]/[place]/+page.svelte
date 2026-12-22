<script lang="ts">
  import OfficialsHead from "$lib/components/officials/OfficialsHead.svelte";
  import PlaceOfficials from "$lib/components/officials/PlaceOfficials.svelte";
  import { placePath, statePath } from "$lib/officials/paths";
  import { breadcrumbJsonLd } from "$lib/officials/profile";
  import { SITE_ORIGIN } from "$lib/utils/racePage";
  import type { PageData } from "./$types";

  export let data: PageData;

  $: path = placePath(data.code, data.slug);
</script>

<OfficialsHead
  title="{data.name}, {data.code} Officials | Smarter.Vote"
  description="Who holds office in {data.name}, {data.stateName}: names, seats, terms and phone numbers, with sources."
  {path}
  jsonLd={{
    "@context": "https://schema.org",
    ...breadcrumbJsonLd(`${SITE_ORIGIN}${path}`, data.name, [
      { name: data.stateName, href: statePath(data.code) },
      ...data.counties.slice(0, 1),
    ]),
  }}
/>

<PlaceOfficials {data} />
