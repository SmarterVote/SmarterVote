<script lang="ts">
  /** Our 2026 campaign research on an official, or a plain note that there is none. */
  import Card from "$lib/components/Card.svelte";
  import IssueTable from "$lib/components/IssueTable.svelte";
  import SourceLink from "$lib/components/SourceLink.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import type { OfficialResearchState } from "$lib/officials/profile";
  import { formatOfficialDate } from "$lib/officials/terms";
  import { cleanDisplayText } from "$lib/utils/racePage";

  export let research: OfficialResearchState;
  export let name: string;

  $: found = research.status === "found" ? research.research : null;
  $: summary = cleanDisplayText(found?.candidate.summary);
  $: summarySources = found?.candidate.summary_sources ?? [];
  $: updated = formatOfficialDate(found?.updatedUtc);
</script>

{#if found}
  <h2 class="h-section">{found.year ?? "Past"} campaign research</h2>
  <p class="mb-4 mt-2 text-sm leading-6 text-content-muted">
    Compiled from public sources and analyzed using AI for our
    <a href="/races/{found.raceId}/" class="text-primary underline">
      {found.raceTitle}
    </a>
    guide{updated ? `, last updated ${updated}` : ""}. It describes
    {name} as a candidate in that election and has not been updated since.
  </p>
  <Card class="p-4 sm:p-6">
    {#if summary}
      <h3 class="mb-2 text-base font-semibold text-content">Summary</h3>
      <p class="text-sm leading-7 text-content-muted sm:text-base">{summary}</p>
      {#if summarySources.length > 0}
        <details class="mt-3">
          <summary class="min-h-6 cursor-pointer text-sm text-content-muted">
            Summary sources ({summarySources.length})
          </summary>
          <ul class="mt-1">
            {#each summarySources as source}
              <li class="wrap-break-word"><SourceLink {source} /></li>
            {/each}
          </ul>
        </details>
      {/if}
    {/if}
    <h3
      class="mb-2 text-base font-semibold text-content"
      class:mt-8={!!summary}
      id="positions"
    >
      Positions on key issues
    </h3>
    <IssueTable
      issues={found.candidate.issues}
      raceId={found.raceId}
      candidateName={found.candidate.name}
    />
    <a href={found.href} class="btn-secondary mt-6">
      See the full {found.year ?? ""} candidate page
      <UiIcon name="arrow-right" size="sm" />
    </a>
  </Card>
{:else if research.status === "unavailable"}
  <h2 class="h-section mb-3">Positions on key issues</h2>
  <Card class="p-4 sm:p-6">
    <p class="text-sm leading-6 text-content-muted">
      We couldn't load our campaign research for this page, so we can't show
      whether we have researched {name}.
      {#if research.href}
        <a href={research.href} class="text-primary underline">
          Open the candidate page
        </a>
      {:else}
        <a href="/elections/" class="text-primary underline">
          Browse our election research
        </a>
      {/if}
    </p>
  </Card>
{:else}
  <h2 class="h-section mb-3">Positions on key issues</h2>
  <Card class="p-4 sm:p-6">
    <p class="font-semibold text-content">
      We have not researched {name}'s positions yet.
    </p>
    <p class="mt-1 text-sm leading-6 text-content-muted">
      That is a gap in our work, not a sign that they have taken no positions.
      The official links on this page are a place to start.
    </p>
  </Card>
{/if}
