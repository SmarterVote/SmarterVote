<script lang="ts">
  import { onMount } from "svelte";
  import TrustPage from "$lib/components/support/TrustPage.svelte";
  import {
    getCheckoutStatus,
    type CheckoutStatus,
  } from "$lib/services/supportService";

  let status: CheckoutStatus | "checking" | "error" | "none" = "checking";

  onMount(async () => {
    const sessionId = new URL(window.location.href).searchParams.get(
      "session_id",
    );
    if (!sessionId) {
      // Arrived by a direct link, not from Stripe: nothing to verify.
      status = "none";
      return;
    }
    try {
      status = await getCheckoutStatus(sessionId);
    } catch {
      status = "error";
    }
  });
</script>

<TrustPage
  title="Checkout status"
  description="Confirm the status of your Smarter.Vote support payment."
  path="/support/success/"
  noindex
>
  <!-- Single persistent live region: the inner panels intentionally carry no
       role=status/alert so each state change is announced exactly once. -->
  <div role="status" aria-live="polite" aria-busy={status === "checking"}>
    {#if status === "confirmed"}
      <div
        class="rounded-xl border border-green-300 bg-green-50 p-6 text-green-900 dark:border-green-800/60 dark:bg-green-950/30 dark:text-green-100"
      >
        <h2 class="h-card mb-2 text-inherit">Payment confirmed</h2>
        <p>
          Thank you — your support goes directly toward election research and
          broader coverage. Stripe will send a receipt to the email provided at
          checkout.
        </p>
      </div>
    {:else if status === "pending"}
      <div
        class="rounded-xl border border-amber-300 bg-amber-50 p-6 text-amber-950 dark:border-amber-800/50 dark:bg-amber-950/30 dark:text-amber-100"
      >
        <h2 class="h-card mb-2 text-inherit">Payment processing</h2>
        <p>
          Stripe has not confirmed the payment yet. Check your receipt or return
          to this page shortly.
        </p>
      </div>
    {:else if status === "none"}
      <div
        class="rounded-xl border border-stroke bg-surface-alt p-6 text-content"
      >
        <h2 class="h-card mb-2 text-inherit">No checkout to confirm</h2>
        <p>
          This page confirms a payment after you return from Stripe checkout. If
          you just made a payment, check for a Stripe receipt in your email.
        </p>
      </div>
    {:else if status === "error"}
      <div
        class="rounded-xl border border-stroke bg-surface-alt p-6 text-content"
      >
        <h2 class="h-card mb-2 text-inherit">
          We could not verify this payment
        </h2>
        <p>
          Do not submit another payment solely because of this message. Check
          for a Stripe receipt or contact us for help.
        </p>
      </div>
    {:else}
      <p
        class="rounded-xl border border-stroke bg-surface-alt p-6 text-content"
      >
        Confirming your payment with Stripe…
      </p>
    {/if}
  </div>
  <p class="text-content-muted">
    If you have any questions about your support payment, <a
      href="/support/"
      class="text-primary underline hover:no-underline"
    >
      contact us
    </a>.
  </p>
</TrustPage>
