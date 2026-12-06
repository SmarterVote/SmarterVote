<script lang="ts">
  import { replaceState } from "$app/navigation";
  import { onMount, tick } from "svelte";
  import { getRace } from "$lib/api";
  import CandidateComparison from "$lib/components/compare/CandidateComparison.svelte";
  import ForecastResultLine from "$lib/components/forecast/ForecastResultLine.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import type {
    Candidate,
    PublicRaceResult,
    Race,
    RaceSummary,
  } from "$lib/types";
  import { liveResults, newestResult, resultGroup } from "$lib/utils/results";
  import { neutralCandidateOrder } from "$lib/utils/candidates";
  import { formatElectionDate } from "$lib/utils/electionDate";

  export let races: RaceSummary[] = [];

  let selectedId = races[0]?.id ?? "";
  let loadedRaces: Record<string, Race> = {};
  let selectedCandidates: Record<string, Candidate[]> = {};
  let loadingId = "";
  let loadError = "";

  function officeLabel(race: RaceSummary): string {
    const office = race.office ?? "Race";
    const normalized = office.toLowerCase();
    if (normalized.includes("house") || normalized.includes("representative")) {
      return "U.S. House";
    }
    if (normalized.includes("senate")) return "U.S. Senate";
    if (normalized.includes("governor") || normalized.includes("gubernatorial"))
      return "Governor";
    return office;
  }

  /** Second line on each race tab, so similar offices stay distinguishable. */
  function raceDetail(race: RaceSummary): string {
    const count = race.candidates.length;
    const candidates = `${count} ${count === 1 ? "candidate" : "candidates"}`;
    return race.contest_stage === "special"
      ? `Special election · ${candidates}`
      : candidates;
  }

  /** A side-by-side comparison needs at least this many candidates. */
  const MIN_COMPARED = 2;

  function activeCandidates(race: Race): Candidate[] {
    return neutralCandidateOrder(
      race.candidates.filter((candidate) => !candidate.withdrawn),
    );
  }

  function candidatesFor(
    race: Race,
    selections: Record<string, Candidate[]>,
  ): Candidate[] {
    const active = activeCandidates(race);
    const selected = selections[race.id];
    if (!selected) return active;
    // Recover from a stale or invalid selection (e.g. a candidate withdrew or
    // the selection dropped below the comparison minimum) instead of leaving
    // the voter stuck on a "not enough candidates" message.
    const valid = active.filter((candidate) =>
      selected.some((picked) => picked.name === candidate.name),
    );
    return valid.length >= Math.min(MIN_COMPARED, active.length)
      ? valid
      : active;
  }

  /**
   * The comparison's native checkbox flips before we refuse the change; put
   * it back so the control matches the (unchanged) selection.
   */
  async function restoreCheckbox(candidateName: string) {
    await tick();
    const panel = document.getElementById("ballot-race-panel");
    panel
      ?.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')
      .forEach((input) => {
        const label = input.closest("label")?.textContent ?? "";
        if (label.includes(candidateName)) input.checked = true;
      });
  }

  function toggleCandidate(race: Race, candidateName: string) {
    const current = candidatesFor(race, selectedCandidates);
    const isSelected = current.some(
      (candidate) => candidate.name === candidateName,
    );
    // Keep at least two candidates selected so the comparison (and its
    // candidate toggles) always stays rendered.
    if (isSelected && current.length <= MIN_COMPARED) {
      void restoreCheckbox(candidateName);
      return;
    }
    const nextNames = new Set(
      isSelected
        ? current
            .filter((candidate) => candidate.name !== candidateName)
            .map((candidate) => candidate.name)
        : [...current.map((candidate) => candidate.name), candidateName],
    );
    selectedCandidates = {
      ...selectedCandidates,
      [race.id]: activeCandidates(race).filter((candidate) =>
        nextNames.has(candidate.name),
      ),
    };
  }

  async function selectRace(raceId: string, updateUrl = true) {
    selectedId = raceId;
    loadError = "";
    if (updateUrl) {
      const url = new URL(window.location.href);
      url.searchParams.set("race", raceId);
      replaceState(url, {});
    }
    if (loadedRaces[raceId] || loadingId === raceId) return;

    loadingId = raceId;
    try {
      const race = await getRace(raceId);
      loadedRaces = { ...loadedRaces, [raceId]: race };
    } catch (caught) {
      loadError =
        caught instanceof Error
          ? caught.message
          : "We could not load this race guide.";
    } finally {
      if (loadingId === raceId) loadingId = "";
    }
  }

  async function focusRace(index: number) {
    const race = races[index];
    if (!race) return;
    await selectRace(race.id);
    await tick();
    document.getElementById(`ballot-race-tab-${race.id}`)?.focus();
  }

  function handleTabKeydown(event: KeyboardEvent, index: number) {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % races.length;
    if (event.key === "ArrowLeft")
      nextIndex = (index - 1 + races.length) % races.length;
    if (event.key === "Home") nextIndex = 0;
    if (event.key === "End") nextIndex = races.length - 1;
    if (nextIndex === null) return;

    event.preventDefault();
    void focusRace(nextIndex);
  }

  onMount(() => {
    const requestedId = new URL(window.location.href).searchParams.get("race");
    const initialId = races.some((race) => race.id === requestedId)
      ? requestedId
      : races[0]?.id;
    if (initialId) void selectRace(initialId, false);
  });

  $: selectedSummary = races.find((race) => race.id === selectedId);
  $: selectedRace = selectedId ? loadedRaces[selectedId] : undefined;
  $: candidates = selectedRace
    ? candidatesFor(selectedRace, selectedCandidates)
    : [];
  // Once a race has votes, lead with the result and mark the forecast row as
  // the pre-election estimate it now is.
  $: currentResult = selectedRace
    ? newestResult(selectedRace.result, $liveResults.get(selectedRace.id))
    : null;
  $: hasResult = resultGroup(currentResult?.status) !== "awaiting";
  $: displayResult =
    currentResult && selectedRace
      ? ({ ...currentResult, id: selectedRace.id } as PublicRaceResult)
      : null;
</script>

{#if races.length}
  <div class="card mt-7 overflow-hidden">
    <div class="border-b border-stroke bg-surface-alt/50 px-5 py-5 sm:px-7">
      <p class="eyebrow">Explore your races</p>
      <h2 class="mt-1 text-xl font-bold text-content">Your matched races</h2>
      <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
        Pick a race to compare its candidates' sourced positions side by side.
        Each race's full page adds polling, the forecast, and complete candidate
        profiles.
      </p>
    </div>

    <div
      class="border-b border-stroke bg-surface/95 px-4 py-4 backdrop-blur-sm sm:px-7 lg:sticky lg:top-[65px] lg:z-20"
    >
      <p
        id="ballot-race-tabs-label"
        class="mb-2 text-xs font-bold uppercase tracking-wider text-content-subtle"
      >
        Your races ({races.length})
      </p>
      <div
        class="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4"
        role="tablist"
        aria-labelledby="ballot-race-tabs-label"
      >
        {#each races as race, index}
          {@const selected = selectedId === race.id}
          <button
            id="ballot-race-tab-{race.id}"
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls="ballot-race-panel"
            aria-label={officeLabel(race)}
            aria-describedby="ballot-race-tab-detail-{race.id}"
            tabindex={selected ? 0 : -1}
            on:click={() => selectRace(race.id)}
            on:keydown={(event) => handleTabKeydown(event, index)}
            class="relative min-h-14 rounded-xl border-2 px-3 py-2.5 text-left transition sm:px-4 {selected
              ? 'border-primary-600 bg-primary-50 shadow-sm dark:border-primary-400 dark:bg-primary-950'
              : 'border-stroke bg-surface-alt hover:border-primary-300 hover:bg-surface dark:hover:border-primary-700'}"
          >
            <span
              class="block text-sm font-bold sm:text-base {selected
                ? 'text-primary-800 dark:text-primary-200'
                : 'text-content'}"
            >
              {officeLabel(race)}
            </span>
            <span
              id="ballot-race-tab-detail-{race.id}"
              class="mt-0.5 block text-xs text-content-muted"
            >
              {raceDetail(race)}
            </span>
            {#if selected}
              <span
                class="absolute right-2.5 top-2.5 h-2.5 w-2.5 rounded-full bg-primary-600 dark:bg-primary-400"
                aria-hidden="true"
              ></span>
            {/if}
          </button>
        {/each}
      </div>
    </div>

    <div
      id="ballot-race-panel"
      role="tabpanel"
      aria-labelledby={selectedId ? `ballot-race-tab-${selectedId}` : undefined}
      class="p-4 sm:p-7"
    >
      {#if loadingId === selectedId}
        <div
          class="flex min-h-64 items-center justify-center text-sm font-semibold text-content-muted"
          aria-live="polite"
        >
          Loading this race comparison…
        </div>
      {:else if loadError && !selectedRace}
        <div role="alert" class="alert-warn">
          <p class="font-bold">This comparison could not be loaded.</p>
          <p class="mt-1">{loadError}</p>
          <button
            type="button"
            class="mt-3 font-bold text-primary-700 hover:underline dark:text-primary-300"
            on:click={() => selectedId && selectRace(selectedId)}
          >
            Try again
          </button>
        </div>
      {:else if selectedRace && selectedSummary}
        <div
          class="mb-5 flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between"
        >
          <div>
            <p
              class="text-xs font-bold uppercase tracking-wider text-content-subtle"
            >
              {officeLabel(selectedSummary)}
            </p>
            <h3 class="mt-1 text-2xl font-bold tracking-tight text-content">
              {selectedRace.title}
            </h3>
            <p class="mt-1 text-sm text-content-muted">
              {formatElectionDate(selectedRace.election_date)}
            </p>
            {#if hasResult && displayResult}
              <div class="mt-3" data-testid="ballot-race-result">
                <ForecastResultLine
                  result={displayResult}
                  href="/races/{selectedRace.id}/"
                  raceLabel={selectedRace.title ?? ""}
                />
              </div>
            {/if}
          </div>
          <div class="shrink-0 sm:text-right">
            <a
              href="/races/{selectedRace.id}/"
              class="btn-primary text-sm font-bold"
            >
              Open full race page <UiIcon name="arrow-right" size="sm" />
            </a>
            <p class="mt-1.5 text-xs text-content-muted">
              Polling, forecast, and complete candidate profiles
            </p>
          </div>
        </div>

        {#if candidates.length >= 2}
          <CandidateComparison
            race={selectedRace}
            {candidates}
            compact
            minSelected={2}
            preElectionForecast={hasResult}
            onToggle={(candidateName) =>
              toggleCandidate(selectedRace, candidateName)}
          />
        {:else}
          <div class="rounded-xl bg-surface-alt p-5 text-sm text-content-muted">
            This guide does not yet have enough active candidates for a
            side-by-side comparison.
          </div>
        {/if}
      {/if}
    </div>
  </div>
{/if}
