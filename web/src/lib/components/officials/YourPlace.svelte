<script lang="ts">
  /** The visitor's county, city or school district: who runs it, then its board. */
  import PeopleList from "./PeopleList.svelte";
  import UiIcon from "$lib/components/UiIcon.svelte";
  import { sharedPhone, type CountyPlace } from "$lib/officials/pages";
  import { documentLink, placePath } from "$lib/officials/paths";
  import { phoneHref } from "$lib/officials/terms";

  export let place: CountyPlace;
  /** Two-letter state code. */
  export let code: string;
  export let today: string;

  $: body = place.sections.find(({ id }) => id === "body");
  $: officers = place.sections
    .filter(({ id }) => id !== "body" && id !== "constables")
    .flatMap(({ people }) => people);
  $: bodyPhone = sharedPhone(body?.people ?? []);
  $: phone = place.phone ?? bodyPhone;
  $: callable = phoneHref(phone);
  // "Ward 1, Position 2": the lookup finds the city but not the ward.
  $: divisions = ["District", "Ward", "Zone"].filter((word) =>
    body?.people.some(({ role }) => role.includes(`${word} `)),
  );
</script>

<div class="space-y-4">
  {#if officers.length > 0}
    <PeopleList people={officers} {today} />
  {/if}
  {#if body && body.people.length > 0}
    <div class="min-w-0">
      <h3 class="text-sm font-semibold text-content">{body.heading}</h3>
      <p class="mb-2 text-sm leading-6 text-content-muted">
        {#if divisions.length > 0}
          We can’t tell which {divisions.join(" or ").toLowerCase()} you live in,
          so all {body.people.length} are here.
        {:else}
          Some may be elected by district or ward. We can’t tell which is yours.
        {/if}
        {body.notes.join(" ")}
      </p>
      <PeopleList people={body.people} {today} hidePhone={bodyPhone !== null} />
    </div>
  {/if}
</div>
<p class="mt-1 flex flex-wrap gap-x-5 text-sm font-semibold">
  <a
    {...documentLink(placePath(code, place.slug))}
    class="inline-flex min-h-11 items-center gap-2 text-primary"
  >
    {place.kind === "county"
      ? `${place.name}, with its judges and prosecutors`
      : `More about ${place.name}`}
    <UiIcon name="arrow-right" size="sm" />
  </a>
  {#if callable}
    <a href={callable} class="inline-flex min-h-11 items-center text-primary">
      Call {place.phone ? "" : `${body?.heading.toLowerCase()}: `}{phone}
    </a>
  {/if}
</p>
