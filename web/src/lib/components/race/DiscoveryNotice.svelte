<!-- Slot: what is known and what has not been researched yet. -->
<div class="alert-info mb-4 flex items-start gap-3">
  <svg
    class="mt-0.5 h-5 w-5 shrink-0 text-primary"
    fill="none"
    stroke="currentColor"
    viewBox="0 0 24 24"
    aria-hidden="true"
  >
    <path
      stroke-linecap="round"
      stroke-linejoin="round"
      stroke-width="2"
      d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
    />
  </svg>
  <div>
    <p class="font-semibold text-content">Limited Data — Discovery Only</p>
    <p class="mt-1">
      <slot />
      <a
        href="https://github.com/SmarterVote/SmarterVote/issues/new/choose"
        target="_blank"
        rel="noopener noreferrer"
        class="inline-link"
      >
        Request a research run
      </a>
      or
      <a href="/support/" class="inline-link">sponsor to help fund it</a>.
    </p>
  </div>
</div>
