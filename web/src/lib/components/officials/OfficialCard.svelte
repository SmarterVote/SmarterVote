<script lang="ts">
  import CandidateAvatar from "$lib/components/CandidateAvatar.svelte";
  import type { OfficialCard } from "$lib/officials/directory";
  import { officeLabel } from "$lib/officials/labels";
  import { officialPath } from "$lib/officials/paths";
  import { formatOfficialDate, hasTermEnded } from "$lib/officials/terms";
  import { partyBadgeClass } from "$lib/utils/party";

  export let card: OfficialCard;
  /** YYYY-MM-DD used to decide whether the listed term is over. */
  export let today: string;

  $: ended = hasTermEnded(card.termEnd, today);
</script>

<a href={officialPath(card.slug)} class="official-card card">
  <CandidateAvatar name={card.name} imageUrl={card.image} size={48} />
  <span class="min-w-0 flex-1">
    <span class="official-card-name">{card.name}</span>
    <span class="official-card-office">{officeLabel(card)}</span>
    <span class="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
      <span
        class="rounded-full px-2 py-0.5 text-xs font-medium {partyBadgeClass(
          card.party,
        )}"
      >
        {card.party}
      </span>
      {#if ended}
        <span class="text-xs text-content-subtle">
          Term ended {formatOfficialDate(card.termEnd)}
        </span>
      {/if}
    </span>
  </span>
</a>

<style lang="postcss">
  @reference "../../../app.css";

  .official-card {
    @apply flex h-full min-w-0 items-start gap-3 p-3 no-underline transition-colors duration-200 hover:border-primary-300 hover:bg-surface-alt;
  }

  .official-card-name {
    @apply block text-sm font-semibold leading-5 text-content;
  }

  .official-card-office {
    @apply block text-xs leading-5 text-content-muted;
  }
</style>
