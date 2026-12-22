<script lang="ts">
  /**
   * Home-address field with optional Google suggestions, resolved to a state
   * and congressional district by the Census geocoder. Shared by My Ballot and
   * the officials finder. The address stays in this component: it goes to
   * those two services only, never into the URL, storage or an event.
   */
  import { createEventDispatcher, onMount } from "svelte";
  import {
    lookupElectionGeography,
    type ElectionGeography,
  } from "$lib/services/electionLookup";
  import {
    abandonAddressSession,
    suggestUsAddresses,
    type AddressSuggestion,
  } from "$lib/services/googlePlaces";
  import { debounce } from "$lib/utils/debounce";
  import { scrollBehavior } from "$lib/utils/motion";

  export let submitLabel: string;
  let className = "";
  export { className as class };

  const dispatch = createEventDispatcher<{
    start: void;
    found: ElectionGeography;
    failed: string;
  }>();

  let address = "";
  let loading = false;
  // Before the scripts run, a click would only reload the page.
  let ready = false;
  onMount(() => (ready = true));
  let suggestions: AddressSuggestion[] = [];
  let suggestionsOpen = false;
  let activeSuggestionIndex = -1;
  let suggestionRequest = 0;
  let addressInput: HTMLInputElement | undefined;

  export function focus() {
    addressInput?.focus();
  }

  const updateSuggestions = debounce(async (query: string, request: number) => {
    try {
      const matches = await suggestUsAddresses(query);
      if (request !== suggestionRequest) return;
      suggestions = matches;
      suggestionsOpen = matches.length > 0;
      activeSuggestionIndex = -1;
    } catch {
      if (request === suggestionRequest) {
        suggestions = [];
        suggestionsOpen = false;
        activeSuggestionIndex = -1;
      }
    }
  }, 600);

  /**
   * On a phone the on-screen keyboard covers the lower half of the screen,
   * so bring the field (and the suggestions under it) to the top.
   */
  function handleAddressFocus() {
    suggestionsOpen = suggestions.length > 0;
    if (
      typeof window.matchMedia === "function" &&
      window.matchMedia("(max-width: 639px)").matches
    ) {
      addressInput?.scrollIntoView({
        behavior: scrollBehavior(),
        block: "start",
      });
    }
  }

  function handleAddressInput() {
    const request = ++suggestionRequest;
    if (address.trim().length < 5) {
      suggestions = [];
      suggestionsOpen = false;
      activeSuggestionIndex = -1;
      return;
    }
    updateSuggestions(address, request);
  }

  async function selectSuggestion(suggestion: AddressSuggestion) {
    suggestionsOpen = false;
    activeSuggestionIndex = -1;
    try {
      address = await suggestion.resolveAddress();
    } catch {
      address = suggestion.text;
      abandonAddressSession();
    }
    suggestions = [];
  }

  function handleAddressKeydown(event: KeyboardEvent) {
    if (event.key === "Escape") {
      if (!suggestionsOpen) return;
      event.preventDefault();
      suggestionsOpen = false;
      activeSuggestionIndex = -1;
      return;
    }

    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!suggestions.length) return;
      event.preventDefault();
      suggestionsOpen = true;
      const direction = event.key === "ArrowDown" ? 1 : -1;
      activeSuggestionIndex =
        (activeSuggestionIndex + direction + suggestions.length) %
        suggestions.length;
      return;
    }

    if (
      event.key === "Enter" &&
      suggestionsOpen &&
      activeSuggestionIndex >= 0
    ) {
      event.preventDefault();
      void selectSuggestion(suggestions[activeSuggestionIndex]);
    }
  }

  async function submit() {
    const query = address.trim();
    if (!query || loading) return;
    loading = true;
    // Drop any pending or in-flight suggestion lookup so it cannot reopen the
    // listbox after the voter has submitted.
    updateSuggestions.cancel();
    suggestionRequest += 1;
    suggestions = [];
    suggestionsOpen = false;
    activeSuggestionIndex = -1;
    abandonAddressSession();
    dispatch("start");
    try {
      const geography = await lookupElectionGeography(query);
      address = "";
      dispatch("found", geography);
    } catch (caught) {
      dispatch(
        "failed",
        caught instanceof Error
          ? caught.message
          : "We could not look up that address.",
      );
    } finally {
      loading = false;
    }
  }
</script>

<form class={className} on:submit|preventDefault={submit}>
  <label for="home-address" class="text-sm font-semibold text-content">
    Home address
  </label>
  <div class="relative">
    <input
      id="home-address"
      bind:this={addressInput}
      bind:value={address}
      on:input={handleAddressInput}
      on:keydown={handleAddressKeydown}
      on:focus={handleAddressFocus}
      required
      autocomplete="street-address"
      role="combobox"
      aria-autocomplete="list"
      aria-controls={suggestionsOpen ? "address-suggestions" : undefined}
      aria-expanded={suggestionsOpen}
      aria-activedescendant={suggestionsOpen && activeSuggestionIndex >= 0
        ? `address-suggestion-${suggestions[activeSuggestionIndex].id}`
        : undefined}
      placeholder="301 W 2nd St, Austin, TX 78701"
      class="mt-2 min-h-[60px] scroll-mt-24 w-full rounded-xl border border-stroke bg-surface px-5 text-base text-content shadow-xs transition placeholder:text-content-subtle hover:border-primary-300 focus:border-primary-500 focus:outline-hidden focus:ring-4 focus:ring-primary-500/15"
    />
    {#if suggestionsOpen}
      <div
        id="address-suggestions"
        role="listbox"
        class="relative z-20 mt-1 w-full overflow-hidden rounded-xl border border-stroke bg-surface py-1 shadow-xl"
      >
        {#each suggestions as suggestion, index}
          <button
            id="address-suggestion-{suggestion.id}"
            type="button"
            role="option"
            aria-selected={index === activeSuggestionIndex}
            on:mouseenter={() => (activeSuggestionIndex = index)}
            on:click={() => selectSuggestion(suggestion)}
            class:bg-surface-alt={index === activeSuggestionIndex}
            class="block min-h-11 w-full px-4 py-3 text-left text-sm text-content hover:bg-surface-alt focus:bg-surface-alt focus:outline-hidden"
          >
            {suggestion.text}
          </button>
        {/each}
        <p
          class="border-t border-stroke px-4 py-1.5 text-right text-xs font-semibold text-content-subtle"
        >
          Powered by Google
        </p>
      </div>
    {/if}
  </div>
  <button
    type="submit"
    disabled={loading || !ready}
    class="btn-primary mt-4 min-h-[56px] w-full rounded-xl text-base"
  >
    {loading ? "Finding your district…" : submitLabel}
  </button>
</form>
