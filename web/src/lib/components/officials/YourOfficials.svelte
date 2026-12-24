<script lang="ts">
  /**
   * The visitor's own officials, from the President down, for the areas their
   * address lookup found. Whatever it could not find is said, never guessed.
   */
  import { onMount } from "svelte";
  import Breadcrumbs from "./Breadcrumbs.svelte";
  import OfficialsHero from "./OfficialsHero.svelte";
  import PeopleList from "./PeopleList.svelte";
  import SectionNav from "./SectionNav.svelte";
  import YourPlace from "./YourPlace.svelte";
  import {
    OUTSIDE_CITY,
    matchPlace,
    type LocalAreas,
  } from "$lib/officials/areas";
  import {
    houseSeatFor,
    type CountyPlace,
    type PersonRow,
    type PlaceTuple,
    type StatePageData,
  } from "$lib/officials/pages";
  import {
    OFFICIALS_PATH,
    countyFilePath,
    documentLink,
    placePath,
  } from "$lib/officials/paths";
  import { ordinal } from "$lib/officials/labels";

  export let data: StatePageData;
  /** Two digits, "00" for an at-large seat. */
  export let district: string;
  /** Null when the lookup found nothing smaller than the district. */
  export let areas: LocalAreas | null = null;
  export let today: string;

  $: seat = houseSeatFor(data.house, district);
  $: congress = [...data.senators, ...(seat?.person ? [seat.person] : [])].map(
    (person): PersonRow =>
      person === seat?.person
        ? { ...person, role: `${houseTitle(person.role)}` }
        : person,
  );
  $: statewide = data.sections.find(({ id }) => id === "statewide")?.people;
  $: number = Number(district);
  $: hasLocal = data.localAsOf !== null;
  $: hasPlaces =
    data.counties.length + data.cities.length + data.schools.length > 0;

  function houseTitle(role: string): string {
    return / District$|^At-large/.test(role)
      ? `U.S. Representative, ${role}`
      : role;
  }

  // State legislature ---------------------------------------------------
  $: chambers = data.sections.flatMap(({ groups }) => groups ?? []);
  $: legislature = areas
    ? [
        {
          title: "State Senator",
          district: areas.senate,
          people: legislators("state-senate", areas.senate),
        },
        {
          title: "State Representative",
          district: areas.house,
          people: legislators("state-house", areas.house),
        },
      ]
    : [];
  $: missingSeats = legislature.filter(({ people }) => people.length === 0);

  function legislators(chamber: string, id: string | null): PersonRow[] {
    const group = chambers.find((entry) => entry.id === chamber);
    return (group?.areas ?? [])
      .flatMap(({ people }) => people)
      .filter(({ role }) => id && role.toLowerCase() === `district ${id}`);
  }

  // County, city and schools ---------------------------------------------
  let places: CountyPlace[] | null = null;
  let failed = false;
  $: county = areas?.county ? matchPlace(data.counties, areas.county) : null;

  onMount(async () => {
    if (!county) return;
    try {
      const response = await fetch(countyFilePath(data.code, county[0]));
      if (!response.ok) throw new Error(String(response.status));
      places = (await response.json()) as CountyPlace[];
    } catch {
      failed = true;
    }
  });

  interface Level {
    id: string;
    heading: string;
    /** Its officials, once the county's file is here. */
    place: CountyPlace | null;
    /** Its page, when we know it. */
    link: PlaceTuple | null;
    missing: string;
    /** The county's file may still name it. */
    pending: boolean;
  }

  function level(
    id: string,
    heading: string,
    kind: CountyPlace["kind"],
    known: readonly PlaceTuple[],
    wanted: string | null,
    missing: string,
    loaded: CountyPlace[] | null,
  ): Level {
    const nearby = (loaded ?? [])
      .filter((place) => place.kind === kind)
      .map((place): PlaceTuple => [place.slug, place.name]);
    const link = wanted
      ? (matchPlace(nearby, wanted) ?? matchPlace(known, wanted))
      : null;
    return {
      id,
      heading: link ? `${heading}: ${link[1]}` : heading,
      place: loaded?.find(({ slug }) => slug === link?.[0]) ?? null,
      link,
      missing,
      pending: !!wanted && wanted !== OUTSIDE_CITY && !loaded,
    };
  }

  $: levels = areas
    ? [
        level(
          "your-county",
          "Your county",
          "county",
          data.counties,
          areas.county,
          "We have no officials on file for your county.",
          places,
        ),
        level(
          "your-city",
          "Your city or town",
          "municipality",
          data.cities,
          areas.city,
          areas.city === OUTSIDE_CITY
            ? "Your address is outside city limits, so you have no mayor or city council. Your county provides local government."
            : "We have no officials on file for your city or town.",
          places,
        ),
        ...(areas.schools.length ? areas.schools : [null]).map((school, i) =>
          level(
            `your-schools${i || ""}`,
            "Your school district",
            "school_district",
            data.schools,
            school,
            "We have not collected your school board yet.",
            places,
          ),
        ),
      ]
    : [];

  $: links = [
    { id: "your-congress", label: "Congress" },
    { id: "your-state", label: "State" },
    ...(areas && hasLocal
      ? [
          { id: "your-county", label: "County" },
          { id: "your-city", label: "City" },
          { id: "your-schools", label: "Schools" },
        ]
      : []),
  ];
</script>

<section aria-labelledby="your-officials" data-testid="your-officials">
  <OfficialsHero
    title="Your officials"
    titleId="your-officials"
    eyebrow="{data.name}{number
      ? `, ${ordinal(number)} Congressional District`
      : ''}"
  >
    <Breadcrumbs slot="before" />
    <a
      href="{OFFICIALS_PATH}#find"
      class="mt-2 inline-flex min-h-11 items-center font-semibold text-primary"
    >
      Look up another address
    </a>
    <SectionNav slot="nav" {links} label="Your officials" />
  </OfficialsHero>

  <div class="page-container py-8 sm:py-10">
    <ol class="ladder">
      <li>
        <h2 class="level">President and Vice President</h2>
        <div class="min-w-0">
          <PeopleList people={data.national} {today} />
        </div>
      </li>
      <li id="your-congress">
        <h2 class="level">Your members of Congress</h2>
        <div class="min-w-0">
          <PeopleList people={congress} {today} layout="feature" />
          {#if !seat}
            <p class="note">
              We have no House member on file for this district.
            </p>
          {:else if !seat.person}
            <p class="note">Your U.S. House seat was vacant when we checked.</p>
          {/if}
          {#if number}
            <p class="note">
              Some states drew new districts for the 2026 election. If yours
              did,
              <a
                href="https://www.house.gov/representatives/find-your-representative"
                target="_blank"
                rel="noopener noreferrer"
                class="text-primary underline"
              >
                confirm your member at House.gov
              </a>.
            </p>
          {/if}
        </div>
      </li>
      {#if data.governor || statewide?.length}
        <li id="your-state">
          <h2 class="level">Statewide</h2>
          <div class="min-w-0">
            <PeopleList
              people={[
                ...(data.governor ? [data.governor] : []),
                ...(statewide ?? []),
              ]}
              {today}
            />
          </div>
        </li>
      {/if}
      {#if areas && hasLocal}
        <li>
          <h2 class="level">Your state legislators</h2>
          <div class="min-w-0">
            <PeopleList
              people={legislature.flatMap(({ title, people }) =>
                people.map((person) => ({
                  ...person,
                  role: `${title}, ${person.role}`,
                })),
              )}
              {today}
              layout="feature"
            />
            {#each missingSeats as seat (seat.title)}
              <p class="note">
                {seat.district
                  ? `We have no ${seat.title.toLowerCase()} on file for District ${seat.district.toUpperCase()}. The seat may be vacant.`
                  : `The lookup did not say which ${seat.title.toLowerCase()} is yours.`}
              </p>
            {/each}
            <p class="note">
              These are the newest district lines. If yours just changed, the
              member for your old district serves until the new term starts.
            </p>
          </div>
        </li>
        {#each levels as { id, heading, place, link, missing, pending } (id)}
          <li {id}>
            <h2 class="level">{heading}</h2>
            <div class="min-w-0">
              {#if place}
                <YourPlace {place} code={data.code} {today} />
              {:else if county && pending && !failed}
                <p class="note" role="status">Loading…</p>
              {:else if link}
                <p class="note">
                  {failed ? "We could not load these officials here." : ""}
                  <a
                    {...documentLink(placePath(data.code, link[0]))}
                    class="text-primary underline"
                  >
                    See who serves {link[1]}
                  </a>
                </p>
              {:else}
                <p class="note">{missing}</p>
              {/if}
            </div>
          </li>
        {/each}
      {:else}
        <li>
          <h2 class="level">State legislature, county, city and schools</h2>
          <div class="min-w-0">
            <p class="max-w-3xl text-sm leading-6 text-content-muted">
              Our lookup finds your congressional district but not these smaller
              areas, so we can’t say which of them are yours.
              {#if hasPlaces}
                <a href="#places" class="text-primary underline">
                  Choose your place from the list
                </a>
                to see who serves there.
              {:else}
                We have not collected these officials for {data.name} yet.
              {/if}
            </p>
          </div>
        </li>
      {/if}
    </ol>
    {#if areas && hasLocal}
      <p class="mt-6 max-w-3xl text-sm leading-6 text-content-muted">
        You can save or share this page’s link. It names the districts and
        places above, not your address.
      </p>
    {/if}
    <div class="mt-8 space-y-6"><slot /></div>
  </div>
</section>

<style lang="postcss">
  @reference "../../../app.css";

  li {
    scroll-margin-top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .ladder > li {
    @apply grid gap-x-10 gap-y-3 border-t border-stroke py-8 first:border-t-0 first:pt-0 lg:grid-cols-[13rem_minmax(0,1fr)];
  }

  /* The level's name stays beside its people while they scroll. */
  .level {
    @apply text-lg font-semibold leading-6 text-content lg:sticky lg:self-start;
    top: calc(var(--site-header-height, 0px) + 1rem);
  }

  .note {
    @apply mt-3 text-sm leading-6 text-content-muted;
  }
</style>
