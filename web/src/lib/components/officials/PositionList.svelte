<script lang="ts">
  /**
   * Positions as an overview: one line per issue, opening to the full text and
   * its sources. Built on <details>, so it works without JavaScript.
   */
  import ConfidenceIndicator from "$lib/components/ConfidenceIndicator.svelte";
  import SourceLink from "$lib/components/SourceLink.svelte";
  import {
    CANONICAL_ISSUES,
    LEGACY_ISSUE_NAMES,
    getIssueDisplayName,
    type CanonicalIssue,
    type IssueKey,
    type IssueStance,
  } from "$lib/types";
  import { hasPublicPosition, hasStance } from "$lib/utils/candidates";
  import { cleanDisplayText } from "$lib/utils/racePage";
  import { collapsedPreview, stancePreview } from "$lib/utils/stance";

  export let issues: Partial<Record<IssueKey, IssueStance>>;
  /** Issues outside this office's powers. */
  export let notApplicable: readonly CanonicalIssue[] = [];

  // Every official's issues come in the same order, whatever the file's.
  const rank = (issue: IssueKey) =>
    CANONICAL_ISSUES.indexOf(
      LEGACY_ISSUE_NAMES[issue] ?? (issue as CanonicalIssue),
    );
  $: entries = (Object.entries(issues ?? {}) as [IssueKey, IssueStance][])
    .filter(([, stance]) => hasStance(stance))
    .sort(([a], [b]) => rank(a) - rank(b));
  $: positions = entries
    .filter(([, stance]) => hasPublicPosition(stance))
    .map(([issue, stance]) => {
      const text = cleanDisplayText(stance.stance) ?? "";
      return {
        issue,
        text,
        preview: collapsedPreview(stancePreview(text), 150),
        confidence: stance.confidence,
        sources: stance.sources ?? [],
      };
    });
  $: none = entries
    .filter(([, stance]) => !hasPublicPosition(stance))
    .map(([issue]) => getIssueDisplayName(issue));

  let list: HTMLElement | undefined;
  let allOpen = false;
  function toggleAll() {
    allOpen = !allOpen;
    for (const item of list?.querySelectorAll("details") ?? [])
      item.open = allOpen;
  }
</script>

{#if positions.length > 0}
  <div class="mb-2 flex items-center justify-between gap-x-4">
    <p class="text-sm text-content-muted">
      {positions.length}
      {positions.length === 1 ? "issue" : "issues"}. Open one for the full
      position and its sources.
    </p>
    <button
      type="button"
      class="btn-ghost -mr-2 shrink-0 px-2"
      on:click={toggleAll}
    >
      {allOpen ? "Close all" : "Open all"}
    </button>
  </div>
  <div class="card overflow-hidden" bind:this={list}>
    {#each positions as position (position.issue)}
      <details class="position">
        <summary class="position-summary">
          <h3 class="position-issue">{getIssueDisplayName(position.issue)}</h3>
          <span class="position-preview">{position.preview}</span>
          <span class="position-toggle" aria-hidden="true"></span>
        </summary>
        <div class="position-detail">
          <p class="max-w-3xl leading-7 text-content">{position.text}</p>
          <div
            class="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-content-muted"
          >
            <ConfidenceIndicator confidence={position.confidence} />
            <span>confidence in the evidence</span>
          </div>
          {#if position.sources.length > 0}
            <ul class="mt-2 wrap-break-word" aria-label="Sources">
              {#each position.sources as source}
                <li><SourceLink {source} /></li>
              {/each}
            </ul>
          {:else}
            <p class="mt-2 text-sm text-content-muted">
              No source is linked for this position.
            </p>
          {/if}
        </div>
      </details>
    {/each}
  </div>
{/if}
{#if none.length > 0}
  <p class="mt-3 text-sm leading-6 text-content-muted">
    <span class="font-semibold text-content">
      We looked and found no public position on:
    </span>
    {none.join(", ")}.
  </p>
{/if}
{#if notApplicable.length > 0 && entries.length === 0}
  <p class="text-sm leading-6 text-content-muted">
    The issues we research are outside this office’s powers, so we did not look
    for positions on them.
  </p>
{:else if notApplicable.length > 0}
  <p class="mt-3 text-sm leading-6 text-content-muted">
    <span class="font-semibold text-content">
      Outside this office’s powers:
    </span>
    {notApplicable.map((issue) => getIssueDisplayName(issue)).join(", ")}. We
    did not research these.
  </p>
{/if}

<style lang="postcss">
  @reference "../../../app.css";

  .position {
    @apply not-first:border-t not-first:border-stroke;
  }

  .position-summary {
    @apply grid min-h-16 cursor-pointer list-none grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-3 hover:bg-surface-alt sm:px-5;
  }

  .position-summary:focus-visible {
    outline-offset: -2px;
  }

  .position-summary::-webkit-details-marker {
    display: none;
  }

  .position-issue {
    @apply text-sm font-semibold leading-5 text-content sm:text-base;
  }

  .position-preview {
    @apply col-start-1 line-clamp-2 text-sm leading-6 text-content-muted;
  }

  .position-toggle {
    @apply col-start-2 row-span-2 row-start-1 mr-1 h-2.5 w-2.5 rotate-45 border-b-2 border-r-2 border-content-subtle transition-transform duration-200;
  }

  @media (min-width: 768px) {
    .position-summary {
      grid-template-columns: 11rem minmax(0, 1fr) auto;
    }
    .position-preview {
      @apply col-start-2;
    }
    .position-toggle {
      @apply col-start-3 row-span-1;
    }
    .position-detail {
      padding-left: calc(1.25rem + 11rem + 1rem);
    }
  }

  .position[open] .position-toggle {
    @apply -rotate-135;
  }

  /* The full text below repeats it. */
  .position[open] .position-preview {
    visibility: hidden;
    height: 0;
  }

  .position-detail {
    @apply px-4 pb-5 text-sm sm:text-base md:pr-12;
  }
</style>
