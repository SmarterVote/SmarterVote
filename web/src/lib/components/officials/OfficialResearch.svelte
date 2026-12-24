<script lang="ts">
  /** Positions, record and background from our research on an official. */
  import SourceLink from "$lib/components/SourceLink.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import PositionList from "./PositionList.svelte";
  import type { OfficialResearch } from "$lib/officials/profile";
  import type { Source } from "$lib/types";
  import { getIssueDisplayName } from "$lib/types";
  import { formatOfficialDate } from "$lib/officials/terms";
  import { careerYears } from "$lib/utils/format";
  import { cleanDisplayText } from "$lib/utils/racePage";

  export let research: OfficialResearch;
  export let name: string;
  /** The office shown in the page header. */
  export let office: string;

  $: origin = research.origin;
  $: summary = cleanDisplayText(research.summary);
  $: record = cleanDisplayText(research.record);
  $: updated = formatOfficialDate(research.updatedUtc);
  $: career = [...research.career].sort(
    (a, b) =>
      (b.end_year ?? 9999) - (a.end_year ?? 9999) ||
      (b.start_year ?? 0) - (a.start_year ?? 0),
  );
  $: hasIssues = Object.keys(research.issues ?? {}).length > 0;
  $: hasBackground = career.length + research.education.length > 0;
</script>

{#snippet sourceList(sources: readonly Source[], label: string)}
  {#if sources.length > 0}
    <details class="mt-2">
      <summary class="source-summary">{label} ({sources.length})</summary>
      <ul class="wrap-break-word">
        {#each sources as source}
          <li><SourceLink {source} /></li>
        {/each}
      </ul>
    </details>
  {/if}
{/snippet}

{#if summary}
  <section id="summary" class="block" aria-labelledby="summary-heading">
    <h2 id="summary-heading" class="h-section">Summary</h2>
    <p class="mt-2 max-w-3xl text-base leading-7 text-content">{summary}</p>
    {@render sourceList(research.summary_sources, "Summary sources")}
  </section>
{/if}

{#if hasIssues || research.notApplicable.length > 0}
  <section id="positions" class="block" aria-labelledby="positions-heading">
    <h2 id="positions-heading" class="h-section mb-1">
      Positions on key issues
    </h2>
    <PositionList
      issues={research.issues}
      notApplicable={research.notApplicable}
    />
  </section>
{/if}

{#if research.actions.length > 0}
  <section id="record" class="block" aria-labelledby="actions-heading">
    <h2 id="actions-heading" class="h-section mb-3">Actions in office</h2>
    <ol class="card">
      {#each research.actions as action}
        <li class="action">
          <p class="text-sm text-content-muted sm:pt-0.5">
            {action.date ? formatOfficialDate(action.date) : "Date not given"}
          </p>
          <div class="min-w-0">
            <h3 class="font-semibold text-content">{action.title}</h3>
            {#if action.issue}
              <p class="text-sm text-content-muted">
                {getIssueDisplayName(action.issue)}
              </p>
            {/if}
            <p class="mt-1 text-sm leading-6 text-content-muted">
              {action.description}
            </p>
            {#if action.sources.length > 0}
              <ul class="mt-1 wrap-break-word" aria-label="Sources">
                {#each action.sources as source}
                  <li><SourceLink {source} /></li>
                {/each}
              </ul>
            {/if}
          </div>
        </li>
      {/each}
    </ol>
  </section>
{:else if record}
  <section id="record" class="block" aria-labelledby="record-heading">
    <h2 id="record-heading" class="h-section">Record in office</h2>
    <p class="mt-2 max-w-3xl text-base leading-7 text-content">{record}</p>
    {@render sourceList(research.record_sources, "Record sources")}
  </section>
{/if}

{#if hasBackground}
  <section id="background" class="block" aria-labelledby="background-heading">
    <h2 id="background-heading" class="h-section mb-3">Background</h2>
    <ul class="card px-4 sm:px-5">
      {#each career as entry}
        <li class="background-line">
          <span class="text-sm text-content-muted">{careerYears(entry)}</span>
          <span class="min-w-0">
            <span class="block font-medium text-content">{entry.title}</span>
            {#if entry.organization}
              <span class="block text-sm text-content-muted">
                {entry.organization}
              </span>
            {/if}
          </span>
        </li>
      {/each}
      {#each research.education as entry}
        <li class="background-line">
          <span class="text-sm text-content-muted">
            {entry.year ?? "Education"}
          </span>
          <span class="min-w-0">
            <span class="block font-medium text-content">
              {[entry.degree, entry.field].filter(Boolean).join(", ") ||
                "Studied"}
            </span>
            <span class="block text-sm text-content-muted">
              {entry.institution}
            </span>
          </span>
        </li>
      {/each}
    </ul>
  </section>
{/if}

<p class="block text-sm leading-6 text-content-muted" id="about-research">
  {#if origin.kind === "race"}
    This research was written for our
    <a href="/races/{origin.raceId}/" class="text-primary underline">
      {origin.raceTitle}
    </a>
    guide{updated ? `, last updated ${updated}` : ""}. It describes {name} as a candidate
    in that election and has not been updated since.
  {:else}
    This research covers {name}{origin.officeLabel &&
    origin.officeLabel !== office
      ? ` as ${origin.officeLabel}`
      : ""}{updated ? `, last updated ${updated}` : ""}.
  {/if}
  It is compiled from public sources and analyzed using AI.
  {#if origin.kind === "race"}
    <a
      href={origin.href}
      class="inline-flex min-h-11 items-center gap-2 font-semibold text-primary"
    >
      See the full {origin.year ?? ""} candidate page
      <UiIcon name="arrow-right" size="sm" />
    </a>
  {/if}
</p>

<style lang="postcss">
  @reference "../../../app.css";

  .block {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .source-summary {
    @apply inline-flex min-h-11 cursor-pointer items-center text-sm font-semibold text-primary hover:underline;
  }

  .action {
    @apply grid gap-1 px-4 py-4 not-first:border-t not-first:border-stroke sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-4 sm:px-5;
  }

  .background-line {
    @apply grid grid-cols-[5.5rem_minmax(0,1fr)] gap-3 py-3 not-first:border-t not-first:border-stroke sm:grid-cols-[9rem_minmax(0,1fr)] sm:gap-4;
  }
</style>
