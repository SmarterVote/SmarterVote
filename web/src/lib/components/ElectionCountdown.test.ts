import { cleanup, render } from "@testing-library/svelte";
import { afterEach, expect, it, vi } from "vitest";
import ElectionCountdown from "./ElectionCountdown.svelte";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it.each([
  ["2026-11-01", "2 days until Election Day"],
  ["2026-11-02", "1 day until Election Day"],
  ["2026-11-03", "Election Day is today"],
  ["2026-11-04", "Election completed"],
])("on %s reads %j", async (today, expected) => {
  vi.useFakeTimers({ now: new Date(`${today}T12:00:00`) });
  const { container, findByText } = render(ElectionCountdown, {
    electionDate: "2026-11-03",
  });
  await vi.advanceTimersByTimeAsync(0);
  expect(await findByText(expected)).toBeTruthy();
  expect(container.textContent).toContain("November 3, 2026");
});
