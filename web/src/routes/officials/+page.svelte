<script lang="ts">
  import OfficialsHead from "$lib/components/officials/OfficialsHead.svelte";
  import OfficialsHome from "$lib/components/officials/OfficialsHome.svelte";
  import type { PageData } from "./$types";

  export let data: PageData;
</script>

<OfficialsHead
  title="Who Represents You? | Smarter.Vote"
  description="Find your elected officials by address or state: who holds each office, how to reach them, their positions and their record, with sources."
  path="/officials/"
/>

<OfficialsHome {data} />
