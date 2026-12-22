<script lang="ts">
  import OfficialsHead from "$lib/components/officials/OfficialsHead.svelte";
  import StateOfficials from "$lib/components/officials/StateOfficials.svelte";
  import { statePath } from "$lib/officials/paths";
  import { breadcrumbJsonLd } from "$lib/officials/profile";
  import { SITE_ORIGIN } from "$lib/utils/racePage";
  import type { PageData } from "./$types";

  export let data: PageData;

  $: path = statePath(data.code);
</script>

<OfficialsHead
  title="{data.name} Elected Officials | Smarter.Vote"
  description={data.localAsOf
    ? `Who holds office in ${data.name}: members of Congress, state officials, legislators, and county, city and school officials, with contacts and sources.`
    : `Who represents ${data.name}: the governor and members of Congress, with contacts, positions and sources.`}
  {path}
  jsonLd={{
    "@context": "https://schema.org",
    ...breadcrumbJsonLd(`${SITE_ORIGIN}${path}`, data.name, []),
  }}
/>

<StateOfficials {data} />
