<script lang="ts">
  import { onMount } from "svelte";
  import Card from "$lib/components/Card.svelte";
  import CandidateAvatar from "$lib/components/CandidateAvatar.svelte";
  import SourceLink from "$lib/components/SourceLink.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import OfficialResearch from "./OfficialResearch.svelte";
  import type { OfficialPageData } from "$lib/officials/profile";
  import type { OfficialSource } from "$lib/officials/types";
  import type { Source } from "$lib/types";
  import { officeLabel } from "$lib/officials/labels";
  import { OFFICIALS_PATH } from "$lib/officials/paths";
  import {
    entryNote,
    formatOfficialDate,
    hasTermEnded,
    isUndatedTermStale,
    periodDates,
    servicePeriods,
    todayIso,
  } from "$lib/officials/terms";
  import { partyBadgeClass } from "$lib/utils/party";
  import { isExternalUrl } from "$lib/utils/url";

  export let data: OfficialPageData;

  // The build date first, so hydration matches; then the reader's real date.
  // The page may be served long after it was built.
  let clientToday = "";
  onMount(() => {
    clientToday = todayIso();
  });
  $: today = clientToday > data.today ? clientToday : data.today;

  $: official = data.official;
  $: asSource = (link: OfficialSource): Source => ({
    ...link,
    type: "website",
    last_accessed: data.asOf,
    is_fresh: true,
  });
  $: ended = hasTermEnded(official.term_end, today);
  $: undatedStale = isUndatedTermStale(official.term_end, data.asOf, today);
  $: asOf = formatOfficialDate(data.asOf);
  $: office = officeLabel(official);
  $: caucusLabel = official.caucus?.replace(
    /^(Democrat)ic$|^(Republican)$/,
    "$1$2s",
  );
  $: note = entryNote(official);
  $: periods = servicePeriods(official.terms);
  $: phoneHref = official.phone
    ? `tel:+1${official.phone.replace(/\D/g, "").replace(/^1(?=\d{10}$)/, "")}`
    : null;
  $: website = isExternalUrl(official.website) ? official.website.trim() : null;
  $: contactUrl = isExternalUrl(official.contact_url)
    ? official.contact_url.trim()
    : null;
  $: hasContact = !!(
    website ||
    contactUrl ||
    official.phone ||
    official.address
  );

  $: facts = [
    { label: "Office", value: office },
    { label: "Party", value: official.party },
    ...(official.caucus
      ? [{ label: "Caucuses with", value: caucusLabel }]
      : []),
    {
      label:
        ended || undatedStale ? "Held this office from" : "In office since",
      value: formatOfficialDate(official.in_office_since),
    },
    {
      label:
        ended || undatedStale ? "Last term we have on file" : "Current term",
      value: official.term_end
        ? `${formatOfficialDate(official.term_start)} – ${formatOfficialDate(official.term_end)}`
        : `Began ${formatOfficialDate(official.term_start)}; our source gives no end date`,
    },
    ...(note ? [{ label: "How they took office", value: note }] : []),
    ...(official.non_voting
      ? [
          {
            label: "Voting",
            value: "Cannot vote on final passage of bills in the House",
          },
        ]
      : []),
  ];

  $: sectionLinks = [
    { id: "office", label: "Office and term" },
    ...(hasContact ? [{ id: "contact", label: "Contact" }] : []),
    {
      id: "research",
      label:
        data.research.status === "found"
          ? `${data.research.research.year ?? "Past"} campaign research`
          : "Positions",
    },
    ...(periods.length > 0
      ? [{ id: "history", label: "Service history" }]
      : []),
    { id: "sources", label: "Links and sources" },
  ];
</script>

<div class="page-container py-6 sm:py-8">
  <nav class="mb-4 sm:mb-6" aria-label="Breadcrumb">
    <a href={OFFICIALS_PATH} class="back-link">
      <UiIcon name="arrow-left" size="sm" />
      All elected officials
    </a>
  </nav>

  {#if ended}
    <div class="alert-warn mb-6" role="note" data-testid="term-ended">
      Term ended {formatOfficialDate(official.term_end)}; this page may be out
      of date. The details below were read on {asOf}.
    </div>
  {:else if undatedStale}
    <div class="alert-warn mb-6" role="note" data-testid="term-undated">
      We last checked who holds this office on {asOf}, and our source gives no
      end date for this term. This page may be out of date.
    </div>
  {/if}

  <div class="official-layout">
    <aside class="official-aside" aria-label="Official profile">
      <Card class="p-5">
        <div class="flex items-start gap-4 lg:flex-col">
          <span class="official-avatar">
            <CandidateAvatar
              name={official.name}
              imageUrl={official.image_url}
              size={128}
              shape="rounded"
              alt={official.name}
              loading="eager"
            />
          </span>
          <div class="min-w-0">
            <h1 class="official-name">{official.name}</h1>
            <p class="mt-1 text-sm leading-6 text-content-muted">{office}</p>
            <p class="mt-2">
              <span
                class="rounded-full px-2.5 py-0.5 text-xs font-medium sm:text-sm {partyBadgeClass(
                  official.party,
                )}"
              >
                {official.party}
              </span>
            </p>
            <p class="mt-3 text-xs text-content-subtle">As of {asOf}</p>
          </div>
        </div>
      </Card>

      <nav class="section-nav card" aria-label="Profile sections">
        <p
          class="px-2 pb-1 text-xs font-semibold uppercase tracking-wider text-content-subtle"
        >
          On this page
        </p>
        <ul>
          {#each sectionLinks as link (link.id)}
            <li><a href="#{link.id}">{link.label}</a></li>
          {/each}
        </ul>
      </nav>
    </aside>

    <div class="min-w-0 space-y-8">
      <section id="office" class="profile-section" tabindex="-1">
        <h2 class="h-section mb-3">Office and term</h2>
        <Card class="p-4 sm:p-6">
          <dl class="fact-list">
            {#each facts as fact (fact.label)}
              <div class="fact">
                <dt>{fact.label}</dt>
                <dd>{fact.value}</dd>
              </div>
            {/each}
          </dl>
        </Card>
      </section>

      {#if hasContact}
        <section id="contact" class="profile-section" tabindex="-1">
          <h2 class="h-section mb-3">Contact</h2>
          <Card class="p-4 sm:p-6">
            <dl class="fact-list">
              {#if website}
                <div class="fact">
                  <dt>Website</dt>
                  <dd>
                    <a
                      href={website}
                      target="_blank"
                      rel="noopener noreferrer"
                      class="contact-link"
                    >
                      {website
                        .replace(/^https?:\/\/(www\.)?/i, "")
                        .replace(/\/$/, "")}
                      <UiIcon name="external" size="sm" />
                    </a>
                  </dd>
                </div>
              {/if}
              {#if contactUrl}
                <div class="fact">
                  <dt>Message</dt>
                  <dd>
                    <a
                      href={contactUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      class="contact-link"
                    >
                      Contact form
                      <UiIcon name="external" size="sm" />
                    </a>
                  </dd>
                </div>
              {/if}
              {#if official.phone}
                <div class="fact">
                  <dt>Phone</dt>
                  <dd>
                    <a href={phoneHref} class="contact-link">
                      {official.phone}
                    </a>
                  </dd>
                </div>
              {/if}
              {#if official.address}
                <div class="fact">
                  <dt>Address</dt>
                  <dd>{official.address}</dd>
                </div>
              {/if}
            </dl>
          </Card>
        </section>
      {/if}

      <section id="research" class="profile-section" tabindex="-1">
        <OfficialResearch research={data.research} name={official.name} />
      </section>

      {#if periods.length > 0}
        <section id="history" class="profile-section" tabindex="-1">
          <h2 class="h-section mb-3">Service history</h2>
          <Card class="p-4 sm:p-6">
            <ol class="space-y-4">
              {#each periods as period, i}
                <li class="border-l-2 border-stroke py-0.5 pl-4">
                  <p class="text-sm font-medium text-content">
                    {officeLabel(period)}
                  </p>
                  <p class="text-sm text-content-muted">
                    {periodDates(period, today, i === 0 && !undatedStale)}
                  </p>
                  <p class="text-xs text-content-subtle">
                    {period.party}{period.terms > 1
                      ? ` · ${period.terms} terms`
                      : ""}
                  </p>
                </li>
              {/each}
            </ol>
          </Card>
        </section>
      {/if}

      <section id="sources" class="profile-section" tabindex="-1">
        <h2 class="h-section mb-3">Links and sources</h2>
        <Card class="p-4 sm:p-6">
          {#if official.links.length > 0}
            <h3 class="text-sm font-semibold text-content">Read more</h3>
            <ul class="mb-5 mt-1 flex flex-wrap gap-x-5">
              {#each official.links as link}
                <li><SourceLink source={asSource(link)} /></li>
              {/each}
            </ul>
          {/if}
          <h3 class="text-sm font-semibold text-content">
            Where the facts on this page come from
          </h3>
          <ul class="mt-1 wrap-break-word">
            {#each official.sources as source}
              <li><SourceLink source={asSource(source)} /></li>
            {/each}
          </ul>
          <p class="mt-4 text-sm leading-6 text-content-muted">
            Sources read on {asOf}. Something wrong?
            <a href="/corrections/" class="text-primary underline">
              Report a correction
            </a>.
          </p>
        </Card>
      </section>
    </div>
  </div>
</div>

<style lang="postcss">
  @reference "../../../app.css";

  .back-link {
    @apply -ml-2 inline-flex min-h-11 items-center gap-2 rounded-lg px-2 text-sm font-semibold text-primary no-underline transition-colors duration-200 hover:bg-surface-alt;
  }

  /* Same sidebar + content column as the candidate page. */
  .official-layout {
    @apply grid items-start gap-6 lg:grid-cols-[17rem_minmax(0,1fr)] lg:gap-8 xl:grid-cols-[19rem_minmax(0,1fr)];
  }

  .official-aside {
    @apply flex min-w-0 flex-col gap-4 lg:self-stretch;
  }

  .official-avatar {
    @apply flex shrink-0;
    --avatar-display-size: 6rem;
  }

  @media (min-width: 1024px) {
    .official-avatar {
      --avatar-display-size: 8rem;
    }
  }

  .official-name {
    @apply text-2xl font-bold leading-tight tracking-tight text-content sm:text-3xl lg:text-2xl;
  }

  .section-nav {
    @apply hidden p-3 lg:sticky lg:top-[calc(var(--site-header-height)+1rem)] lg:block;
  }

  .section-nav a {
    @apply flex min-h-10 items-center rounded-lg px-2 py-2 text-sm font-semibold text-primary no-underline hover:bg-surface-alt;
  }

  .profile-section {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .profile-section:focus {
    outline: none;
  }

  .fact-list {
    @apply space-y-3;
  }

  .fact {
    @apply grid gap-x-4 gap-y-0.5 sm:grid-cols-[11rem_minmax(0,1fr)];
  }

  .fact dt {
    @apply text-sm text-content-subtle;
  }

  .fact dd {
    @apply min-w-0 text-sm text-content wrap-break-word;
  }

  .contact-link {
    @apply inline-flex min-h-6 items-center gap-1.5 text-primary underline hover:no-underline;
  }
</style>
