<script lang="ts">
  import { nextElectionText } from "$lib/officials/elections";
  import { onMount } from "svelte";
  import CandidateAvatar from "$lib/components/CandidateAvatar.svelte";
  import SourceLink from "$lib/components/SourceLink.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import Breadcrumbs from "./Breadcrumbs.svelte";
  import OfficialResearch from "./OfficialResearch.svelte";
  import PeopleList from "./PeopleList.svelte";
  import SectionNav from "./SectionNav.svelte";
  import type { OfficialPageData } from "$lib/officials/profile";
  import type { OfficialSource } from "$lib/officials/types";
  import type { Source } from "$lib/types";
  import { documentLink } from "$lib/officials/paths";
  import {
    formatOfficialDate,
    hasTermEnded,
    isUndatedTermStale,
    periodDates,
    phoneHref,
    termStatus,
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
  $: links = official.links.filter(
    (link) => !official.sources.some((source) => source.url === link.url),
  );
  $: ended = hasTermEnded(official.term_end, today);
  $: undatedStale = isUndatedTermStale(official.term_end, data.asOf, today);
  $: asOf = formatOfficialDate(data.asOf);
  $: status = termStatus(official, data.asOf, today);
  $: caucusLabel = official.caucus?.replace(
    /^(Democrat)ic$|^(Republican)$/,
    "$1$2s",
  );

  const safeUrl = (url: string | null) =>
    isExternalUrl(url) ? url.trim() : null;
  $: phone = phoneHref(official.phone);
  $: website = safeUrl(official.website);
  $: contactUrl = safeUrl(official.contact_url);
  $: hasContact = !!(
    official.phone ||
    official.email ||
    website ||
    contactUrl ||
    official.address
  );

  $: research = data.research;
  $: found = research.status === "found" ? research.research : null;

  // The status line gives the term; dates are listed only when the record is
  // out of date and has no status line.
  $: old = ended || undatedStale;
  $: hasTermDates = !!(
    official.in_office_since ||
    official.term_start ||
    official.term_end
  );
  /** How much of the term has passed, in percent. */
  $: served = termServed(official.term_start, official.term_end, today);
  function termServed(start: string | null, end: string | null, now: string) {
    if (!start || !end) return null;
    const share =
      (Date.parse(now) - Date.parse(start)) /
      (Date.parse(end) - Date.parse(start));
    return share >= 0 && share <= 1 ? Math.round(share * 100) : null;
  }

  $: facts = [
    {
      label: "Held this office from",
      value: old ? formatOfficialDate(official.in_office_since) : null,
    },
    {
      label: "Last term we have on file",
      value: !old
        ? null
        : official.term_start && official.term_end
          ? `${formatOfficialDate(official.term_start)} – ${formatOfficialDate(official.term_end)}`
          : official.term_end
            ? `Ended ${formatOfficialDate(official.term_end)}`
            : null,
    },
    {
      label: "Next regular election",
      value:
        official.election &&
        nextElectionText(official.election, official, today),
    },
    { label: "Term limits", value: official.election?.limit },
    { label: "Took office", value: official.entry_note },
    {
      label: "Voting",
      value: official.non_voting
        ? "Cannot vote on final passage of bills in the House"
        : null,
    },
    { label: "Office address", value: official.address },
  ].filter((fact): fact is { label: string; value: string } => !!fact.value);

  $: sectionLinks = [
    ...(found?.summary ? [{ id: "summary", label: "Summary" }] : []),
    ...(found && Object.keys(found.issues ?? {}).length > 0
      ? [{ id: "positions", label: "Positions" }]
      : []),
    ...(found && (found.actions.length > 0 || found.record)
      ? [{ id: "record", label: "Record in office" }]
      : []),
    ...(found && found.career.length + found.education.length > 0
      ? [{ id: "background", label: "Background" }]
      : []),
    ...(official.history.length > 0
      ? [{ id: "history", label: "Service history" }]
      : []),
    { id: "sources", label: "Sources" },
  ];
</script>

<header class="dark band bg-primary-950 text-content">
  <div class="page-container py-6 sm:py-10">
    <Breadcrumbs parents={official.parents} />
    <div class="profile-head">
      <span class="official-avatar">
        <CandidateAvatar
          name={official.name}
          imageUrl={official.image_url}
          size={160}
          shape="rounded"
          alt={official.name}
          loading="eager"
        />
      </span>
      <div class="min-w-0">
        <h1 class="official-name">{official.name}</h1>
        <p class="official-office">
          <span class="font-semibold text-content">{official.title}</span>
          {#if official.area}
            <span class="block">{official.area}</span>
          {/if}
        </p>
        {#if official.party || official.nonpartisan}
          <p class="mt-3 flex flex-wrap items-center gap-2 text-sm">
            {#if official.party}
              <span
                class="rounded-full px-2.5 py-0.5 font-medium {partyBadgeClass(
                  official.party,
                )}"
              >
                {official.party}
              </span>
            {/if}
            {#if caucusLabel}
              <span class="text-content-muted">
                Caucuses with {caucusLabel}
              </span>
            {/if}
            {#if official.nonpartisan}
              <span class="text-content-muted">Nonpartisan office</span>
            {/if}
          </p>
        {/if}
      </div>
      <div class="profile-more">
        {#if hasTermDates && !old}
          <p class="text-base text-content">{status}</p>
          {#if served !== null}
            <div class="term" aria-hidden="true">
              <span style="width: {served}%"></span>
            </div>
          {/if}
        {/if}
        {#if official.description}
          <p class="text-sm leading-6 text-content-muted">
            {official.description}
          </p>
        {/if}
        {#if !hasTermDates && !old}
          <p class="text-sm leading-6 text-content-muted">{status}</p>
        {/if}
        {#if hasContact}
          <ul class="contact" aria-label="Contact {official.name}">
            {#if official.phone}
              <li>
                {#if phone}
                  <a href={phone} class="btn-primary">
                    Call {official.phone}
                  </a>
                {:else}
                  <span class="text-sm text-content">
                    Phone {official.phone}
                  </span>
                {/if}
              </li>
            {/if}
            {#if official.email}
              <li>
                <a href="mailto:{official.email}" class="btn-secondary">
                  Email
                </a>
              </li>
            {/if}
            {#if contactUrl}
              <li>
                <a
                  href={contactUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  class="btn-secondary"
                >
                  Contact form <UiIcon name="external" size="sm" />
                </a>
              </li>
            {/if}
            {#if website}
              <li>
                <a
                  href={website}
                  target="_blank"
                  rel="noopener noreferrer"
                  class="btn-secondary"
                >
                  Website <UiIcon name="external" size="sm" />
                </a>
              </li>
            {/if}
          </ul>
        {:else}
          <p class="mt-3 text-sm text-content-muted">
            Our sources do not publish a phone number, email or website for this
            office.
          </p>
        {/if}
      </div>
      {#if facts.length > 0}
        <dl class="profile-facts" aria-label="About this office">
          {#each facts as fact (fact.label)}
            <div>
              <dt class="text-sm text-content-subtle">{fact.label}</dt>
              <dd class="text-sm leading-6 text-content wrap-break-word">
                {fact.value}
              </dd>
            </div>
          {/each}
        </dl>
      {/if}
    </div>
  </div>
</header>
{#if found}<SectionNav links={sectionLinks} />{/if}

<div class="page-container official-profile pb-6 pt-2">
  {#if ended}
    <div class="alert-warn mt-4" role="note" data-testid="term-ended">
      Term ended {formatOfficialDate(official.term_end)}; this page may be out
      of date. We last checked on {asOf}.
    </div>
  {:else if undatedStale}
    <div class="alert-warn mt-4" role="note" data-testid="term-undated">
      We last checked who holds this office on {asOf}, and our source gives no
      end date for this term. This page may be out of date.
    </div>
  {/if}

  <div class="official-layout" class:has-aside={found}>
    <div class="min-w-0 space-y-10">
      {#if found}
        <OfficialResearch
          research={found}
          name={official.name}
          office={official.office}
        />
      {/if}

      {#if data.colleagues && data.colleagues.people.length > 0 && !found}
        <section aria-labelledby="colleagues-heading">
          <h2 id="colleagues-heading" class="h-section mb-3">
            {data.colleagues.heading}
          </h2>
          <PeopleList people={data.colleagues.people} {today} />
          <a
            {...documentLink(data.colleagues.href)}
            class="mt-2 inline-flex min-h-11 items-center gap-2 text-sm font-semibold text-primary"
          >
            {data.colleagues.linkText}
            <UiIcon name="arrow-right" size="sm" />
          </a>
        </section>
      {/if}

      {#if research.status !== "found"}
        <section
          id="research"
          class="anchor"
          aria-labelledby="research-heading"
        >
          <h2 id="research-heading" class="h-section">
            Positions on key issues
          </h2>
          <p class="mt-2 max-w-3xl text-sm leading-6 text-content-muted">
            {#if research.status === "unavailable"}
              We couldn’t load our research for this page, so we can’t show
              whether we have researched {official.name}.
              {#if research.href}
                <a href={research.href} class="text-primary underline">
                  Open the candidate page
                </a>
              {/if}
            {:else}
              We have not researched {official.name}’s positions yet. That is a
              gap in our work, not a sign that they have taken none.
            {/if}
          </p>
        </section>
      {/if}

      {#if official.history.length > 0}
        <section id="history" class="anchor" aria-labelledby="history-heading">
          <h2 id="history-heading" class="h-section mb-3">Service history</h2>
          <ol class="card px-4 sm:px-5">
            {#each official.history as period, i}
              <li class="py-3 not-first:border-t not-first:border-stroke">
                <p class="font-medium text-content">{period.label}</p>
                <p class="text-sm leading-6 text-content-muted">
                  {[
                    periodDates(period, today, i === 0 && !undatedStale),
                    period.terms > 1 ? `${period.terms} terms` : "",
                    period.party,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </li>
            {/each}
          </ol>
        </section>
      {/if}

      <section id="sources" class="anchor" aria-labelledby="sources-heading">
        <h2 id="sources-heading" class="h-section">Sources</h2>
        <p class="mt-2 text-sm leading-6 text-content-muted">
          Name, office and contact details come from these sources, read on
          {asOf}.
          {#if official.confidence === "confirmed"}
            The office itself or two separate sources confirm them.
          {:else if official.confidence === "single_source"}
            Only one source lists this person so far.
          {/if}
        </p>
        <ul class="mt-1 wrap-break-word">
          {#each official.sources as source}
            <li><SourceLink source={asSource(source)} /></li>
          {/each}
        </ul>
        {#if official.election && official.election.sources.length > 0}
          <h3 class="mt-4 text-sm font-semibold text-content">
            Elections and term limits
          </h3>
          <ul class="mt-1 wrap-break-word">
            {#each official.election.sources as source}
              <li><SourceLink source={asSource(source)} /></li>
            {/each}
          </ul>
        {/if}
        {#if links.length > 0}
          <h3 class="mt-4 text-sm font-semibold text-content">Read more</h3>
          <ul class="mt-1 flex flex-wrap gap-x-5">
            {#each links as link}
              <li><SourceLink source={asSource(link)} /></li>
            {/each}
          </ul>
        {/if}
        <p class="mt-4 text-sm leading-6 text-content-muted">
          Something wrong?
          <a href="/corrections/" class="text-primary underline">
            Report a correction
          </a>.
        </p>
      </section>
    </div>

    {#if found && data.colleagues && data.colleagues.people.length > 0}
      <aside class="card p-5" aria-labelledby="colleagues-heading">
        <h2 id="colleagues-heading" class="h-card">
          {data.colleagues.heading}
        </h2>
        <ul class="mt-2">
          {#each data.colleagues.people as person (person.slug)}
            <li>
              <a
                {...documentLink(`/officials/${person.slug}/`)}
                class="colleague"
              >
                <CandidateAvatar
                  name={person.name}
                  imageUrl={person.image}
                  size={36}
                />
                <span class="min-w-0">
                  <span class="block font-semibold text-content">
                    {person.name}
                  </span>
                  <span class="block text-xs text-content-muted">
                    {person.role}
                  </span>
                </span>
              </a>
            </li>
          {/each}
        </ul>
        <a
          {...documentLink(data.colleagues.href)}
          class="mt-1 inline-flex min-h-11 items-center gap-2 text-sm font-semibold text-primary"
        >
          {data.colleagues.linkText}
          <UiIcon name="arrow-right" size="sm" />
        </a>
      </aside>
    {/if}
  </div>
</div>

<style lang="postcss">
  @reference "../../../app.css";

  /* Source links are compact elsewhere; lists of them here need room to tap. */
  .official-profile :global(li > a[target="_blank"]) {
    @apply min-h-11;
  }

  .term {
    @apply mb-4 mt-2 h-1.5 max-w-sm overflow-hidden rounded-full bg-primary-900;
  }

  .term span {
    @apply block h-full rounded-full bg-primary-400;
  }

  .profile-head {
    @apply mt-3 grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-4 gap-y-4 sm:gap-x-8;
  }

  .profile-more {
    @apply col-span-2 min-w-0;
  }

  .official-avatar {
    @apply flex shrink-0;
    --avatar-display-size: 5.5rem;
  }

  @media (min-width: 640px) {
    .official-avatar {
      @apply row-span-2;
      --avatar-display-size: 10rem;
    }
    .profile-more {
      @apply col-span-1 col-start-2;
    }
  }

  .official-name {
    @apply text-2xl font-bold leading-tight tracking-tight text-content wrap-break-word sm:text-4xl;
  }

  .official-office {
    @apply mt-1 text-base leading-6 text-content-muted sm:mt-2 sm:text-lg sm:leading-7;
  }

  .profile-facts {
    @apply col-span-2 space-y-3 border-t border-stroke pt-4 sm:col-span-1 sm:col-start-2;
  }

  @media (min-width: 1024px) {
    .profile-head {
      grid-template-columns: auto minmax(0, 1fr) 17rem;
    }
    .profile-facts {
      @apply col-start-3 row-span-2 row-start-1 h-full border-l border-t-0 pl-8 pt-1;
    }
    .has-aside {
      grid-template-columns: minmax(0, 1fr) 19rem;
    }
  }

  .contact {
    @apply mt-4 flex flex-wrap items-center gap-2;
  }

  .official-layout {
    @apply mt-8 grid items-start gap-10;
  }

  .anchor {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .colleague {
    @apply -mx-2 flex min-h-14 items-center gap-3 rounded-lg px-2 py-1.5 text-sm no-underline hover:bg-surface-alt;
  }
</style>
