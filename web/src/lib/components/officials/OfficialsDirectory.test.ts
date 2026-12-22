import { cleanup, fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OfficialsDirectory from "./OfficialsDirectory.svelte";
import { directoryCards } from "$lib/officials/directory";
import { OFFICIALS_FIXTURE } from "$lib/officials/__fixtures__/officials";

const { replaceState, afterNavigateCallbacks } = vi.hoisted(() => ({
  replaceState: vi.fn(),
  afterNavigateCallbacks: [] as Array<(nav: { to: { url: URL } }) => void>,
}));

vi.mock("$app/navigation", () => ({
  replaceState,
  afterNavigate: (cb: (nav: { to: { url: URL } }) => void) =>
    afterNavigateCallbacks.push(cb),
}));
vi.mock("$app/stores", async () => {
  const { readable } = await import("svelte/store");
  return {
    page: readable({ url: new URL("https://smarter.vote/officials/") }),
  };
});

const data = {
  asOf: OFFICIALS_FIXTURE.as_of,
  today: "2026-12-22",
  cards: directoryCards(OFFICIALS_FIXTURE.officials),
  vacancies: OFFICIALS_FIXTURE.vacancies,
};

const profileLinks = () =>
  screen
    .queryAllByRole("link", { hidden: true })
    .map((link) => link.getAttribute("href") ?? "")
    .filter((href) => /^\/officials\/.+/.test(href));

beforeEach(() => {
  vi.useFakeTimers({
    now: new Date("2026-12-22T17:00:00Z"),
    toFake: ["Date"],
  });
  replaceState.mockClear();
  afterNavigateCallbacks.length = 0;
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("OfficialsDirectory", () => {
  it("links every official and notes vacancies", () => {
    render(OfficialsDirectory, { data });
    expect(profileLinks()).toHaveLength(OFFICIALS_FIXTURE.officials.length);
    expect(
      screen.getByText("Vacant: U.S. House, Texas's 18th District"),
    ).toBeTruthy();
    expect(screen.queryByTestId("terms-ended")).toBeNull();
  });

  it("filters by office, state and party and writes the URL", async () => {
    render(OfficialsDirectory, { data });
    await fireEvent.click(screen.getByRole("button", { name: "Senate" }));
    expect(profileLinks()).toEqual(["/officials/sam-senator/"]);
    expect(String(replaceState.mock.lastCall?.[0])).toContain("office=senate");

    await fireEvent.change(screen.getByLabelText("State"), {
      target: { value: "OH" },
    });
    expect(screen.getByTestId("officials-no-match")).toBeTruthy();

    await fireEvent.click(
      screen.getByRole("button", { name: "Clear all filters" }),
    );
    expect(profileLinks()).toHaveLength(OFFICIALS_FIXTURE.officials.length);
  });

  it("adopts filters from a shared link", async () => {
    render(OfficialsDirectory, { data });
    const url = new URL("https://smarter.vote/officials/?state=tx&q=sample");
    for (const cb of afterNavigateCallbacks) cb({ to: { url } });
    await vi.waitFor(() =>
      expect(profileLinks()).toEqual(["/officials/alex-sample/"]),
    );
  });

  it("warns once listed terms have ended", async () => {
    vi.setSystemTime(new Date("2027-01-05T17:00:00Z"));
    render(OfficialsDirectory, { data });
    await vi.waitFor(() =>
      expect(screen.getByTestId("terms-ended").textContent).toContain(
        "The listed terms of 2 officials have",
      ),
    );
    expect(screen.getAllByText("Term ended January 3, 2027")).toHaveLength(2);
  });

  it("explains an empty data file", () => {
    render(OfficialsDirectory, { data: { ...data, cards: [], vacancies: [] } });
    expect(screen.getByTestId("officials-empty")).toBeTruthy();
  });
});
