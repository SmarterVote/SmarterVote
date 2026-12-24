<script lang="ts">
  import type { RaceResult, RaceSummary } from "$lib/types";
  import CandidateAvatar from "$lib/components/CandidateAvatar.svelte";
  import { nameWithParty, partyAbbr, partyRing } from "$lib/utils/party";
  import { officeShortName } from "$lib/utils/office";
  import { raceShortLabel } from "$lib/utils/forecastPresentation";
  import { formatElectionDate } from "$lib/utils/electionDate";
  import { raceDisplayTitle } from "$lib/utils/raceTitle";
  import { neutralCandidateOrder } from "$lib/utils/candidates";
  import {
    namesWinner,
    resultGroup,
    resultStatusLabel,
  } from "$lib/utils/results";

  export let race: RaceSummary;
  /** The race's result, when one has been reported; shown in the footer. */
  export let result:
    | Pick<RaceResult, "status" | "winner_name" | "winner_party">
    | null
    | undefined = undefined;

  function formatDate(dateString: string): string {
    return formatElectionDate(dateString, {
      month: "short",
      day: "numeric",
      year: "numeric",
    });
  }

  /** Unrecognised offices show their own text, truncated to fit the badge. */
  function getOfficeBadge(office: string | null | undefined): string {
    if (!office) return "Race";
    return (
      officeShortName(office) ??
      (office.length > 22 ? office.slice(0, 22) + "…" : office)
    );
  }

  $: badge = getOfficeBadge(race.office);
  $: location = raceShortLabel(race);

  $: candidates = neutralCandidateOrder(race.candidates);

  /** "Projected winner: Name (D)", "Counting", or nothing before any count. */
  function resultLine(row: typeof result): string | null {
    if (!row || resultGroup(row.status) === "awaiting") return null;
    const label = resultStatusLabel(row.status);
    if (namesWinner(row.status) && row.winner_name) {
      return `${label}: ${nameWithParty(row.winner_name, row.winner_party)}`;
    }
    return label;
  }

  $: resultText = resultLine(result);
</script>

<a
  href="/races/{race.id}/"
  class="card group flex h-full flex-col overflow-hidden transition-all duration-200 hover:border-primary-400 hover:shadow-md dark:hover:border-primary-500"
>
  <!-- Card header: office + compact location (one row, even for House) -->
  <div class="flex items-center gap-2 px-4 pb-3 pt-4">
    <span
      class="inline-flex items-center rounded-full bg-surface-alt px-2.5 py-0.5 text-xs font-semibold text-content-muted"
    >
      {badge}
    </span>
    {#if location}
      <span
        class="inline-flex items-center rounded-full border border-stroke px-2.5 py-0.5 text-xs font-medium tabular-nums text-content-muted"
        data-testid="race-location"
        title={race.jurisdiction || undefined}
      >
        {location}
      </span>
    {/if}
  </div>

  <!-- Race title -->
  <div class="px-4 pb-3">
    <h3
      class="text-sm font-semibold leading-snug text-content transition-colors line-clamp-2 group-hover:text-primary-700 dark:group-hover:text-primary-300"
    >
      {raceDisplayTitle(race)}
    </h3>
  </div>

  <!-- Candidate avatars + names -->
  <div class="px-4 pb-4">
    <ul class="grid grid-cols-2 gap-3">
      {#each candidates as candidate}
        <li class="flex min-w-0 items-center gap-2">
          <CandidateAvatar
            name={candidate.name ?? ""}
            imageUrl={candidate.image_url}
            size={36}
            class="border-0! text-xs! ring-2 {partyRing(candidate.party)}"
          />
          <div class="min-w-0">
            <p class="text-xs font-medium leading-4 text-content line-clamp-2">
              {candidate.name}
            </p>
            {#if candidate.party}
              <p class="text-xs text-content-subtle">
                {partyAbbr(candidate.party)}
              </p>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
  </div>

  <!-- Footer: date + view race, pinned to the bottom so rows align -->
  <div
    class="mt-auto flex items-center justify-between gap-2 border-t border-stroke px-4 py-2.5 text-xs"
  >
    {#if resultText}
      <span
        class="min-w-0 truncate font-medium text-content"
        data-testid="race-result"
        title={resultText}
      >
        {resultText}
      </span>
    {:else}
      <span class="text-content-subtle">{formatDate(race.election_date)}</span>
    {/if}
    <span
      class="inline-flex shrink-0 items-center gap-1 font-medium text-primary-700 dark:text-primary-300"
    >
      View race
      <svg
        class="h-3.5 w-3.5 transition-transform duration-150 group-hover:translate-x-0.5"
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
        aria-hidden="true"
      >
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2.5"
          d="M9 5l7 7-7 7"
        />
      </svg>
    </span>
  </div>
</a>
