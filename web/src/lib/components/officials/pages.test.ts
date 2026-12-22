import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import OfficialsHome from "./OfficialsHome.svelte";
import PlaceOfficials from "./PlaceOfficials.svelte";
import StateOfficials from "./StateOfficials.svelte";
import { indexStateFile } from "$lib/officials/data.server";
import { buildLocalIndex } from "$lib/officials/localIndex";
import { officialsHome, placePage, statePage } from "$lib/officials/pages";
import { buildSearchIndex } from "$lib/utils/searchIndex";
import { OFFICIALS_FIXTURE } from "$lib/officials/__fixtures__/officials";
import { STATE_FIXTURE } from "$lib/officials/__fixtures__/state";

const { afterNavigateCallbacks, localIndex } = vi.hoisted(() => ({
  afterNavigateCallbacks: [] as Array<(nav: { to: { url: URL } }) => void>,
  localIndex: { fail: false },
}));
vi.mock("$app/navigation", () => ({
  replaceState: vi.fn(),
  afterNavigate: (cb: (nav: { to: { url: URL } }) => void) =>
    afterNavigateCallbacks.push(cb),
}));
vi.mock("$app/stores", async () => {
  const { writable } = await import("svelte/store");
  return { page: writable({ state: {} }) };
});
vi.mock("$lib/api", () => ({
  getSearchIndex: async () =>
    buildSearchIndex([], OFFICIALS_FIXTURE.officials, true),
  getLocalSearchIndex: async () => {
    if (localIndex.fail) throw new Error("offline");
    return buildLocalIndex([indexStateFile(STATE_FIXTURE)]);
  },
}));

const TODAY = "2026-12-22";
const state = indexStateFile(STATE_FIXTURE);
const text = () => document.body.textContent?.replace(/\s+/g, " ") ?? "";

beforeEach(() => {
  afterNavigateCallbacks.length = 0;
  localIndex.fail = false;
  sessionStorage.clear();
  vi.useFakeTimers({
    now: new Date(`${TODAY}T17:00:00Z`),
    toFake: ["Date"],
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  window.history.replaceState({}, "", "/");
});

const navigate = (href: string) => {
  for (const cb of afterNavigateCallbacks)
    cb({ to: { url: new URL(href, "https://smarter.vote") } });
};

describe("OfficialsHome", () => {
  const renderHome = () =>
    render(OfficialsHome, {
      data: officialsHome(OFFICIALS_FIXTURE, [state], TODAY),
    });

  it("links every state without needing the map or scripts", () => {
    renderHome();
    expect(
      screen.getByRole("link", { name: /^Texas$/ }).getAttribute("href"),
    ).toBe("/officials/state/tx/");
    expect(screen.getByRole("link", { name: /Arkansas.*local/ })).toBeTruthy();
    expect(text()).toContain("2 members, 1 vacant seats");
  });

  it("searches people and places of every level from the URL", async () => {
    renderHome();
    navigate("/officials/?q=elm+springs");
    const results = await screen.findByTestId("officials-results");
    await waitFor(() =>
      expect(within(results).getByText("Pat Placeholder")).toBeTruthy(),
    );
    expect(
      within(results)
        .getByRole("link", { name: /^Elm Springs Arkansas$/ })
        .getAttribute("href"),
    ).toBe("/officials/state/ar/elm-springs/");
  });

  it("admits when local names could not be searched", async () => {
    localIndex.fail = true;
    renderHome();
    await fireEvent.input(screen.getByLabelText(/Search by name/), {
      target: { value: "zzzz" },
    });
    await waitFor(() =>
      expect(text()).toContain("State and local officials could not be loaded"),
    );
  });

  it("offers the last address lookup again", async () => {
    sessionStorage.setItem(
      "smarterVote.ballot",
      JSON.stringify({ state: "Arkansas", district: "03", raceIds: ["x"] }),
    );
    renderHome();
    const link = await screen.findByRole("link", {
      name: "Arkansas, District 3",
    });
    expect(link.getAttribute("href")).toBe("/officials/state/ar/?district=03");
  });

  it("opens the section an old filter link asked for", async () => {
    Element.prototype.scrollIntoView = vi.fn();
    renderHome();
    navigate("/officials/?office=senate");
    await waitFor(() =>
      expect(
        (document.getElementById("senate") as HTMLDetailsElement).open,
      ).toBe(true),
    );
  });

  it("warns once terms are over", async () => {
    vi.setSystemTime(new Date("2030-01-05T17:00:00Z"));
    renderHome();
    await waitFor(() => expect(screen.getByTestId("terms-ended")).toBeTruthy());
  });
});

describe("StateOfficials", () => {
  it("calls uncollected officials our gap, not an absence", () => {
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    expect(text()).toContain("That is a gap in our work");
    expect(text()).toContain("18th District: vacant when we checked.");
    expect(screen.queryByTestId("your-officials")).toBeNull();
  });

  it("shows the visitor's own officials for a looked-up district", async () => {
    window.history.replaceState({}, "", "/officials/state/tx/?district=07");
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    const yours = within(await screen.findByTestId("your-officials"));
    expect(yours.getByText("Pat President")).toBeTruthy();
    expect(yours.getByText("Alex Sample")).toBeTruthy();
    expect(text()).toContain("so we can’t say which of them are yours");
    // Named once: the list below leaves out the visitor's own member.
    expect(screen.getAllByText("Alex Sample")).toHaveLength(1);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("says when the visitor's seat is vacant", async () => {
    window.history.replaceState({}, "", "/officials/state/tx/?district=18");
    render(StateOfficials, {
      data: statePage("tx", OFFICIALS_FIXTURE, null, TODAY),
    });
    await waitFor(() =>
      expect(text()).toContain("Your U.S. House seat was vacant"),
    );
  });

  it("filters places and names the ones without officials", async () => {
    render(StateOfficials, {
      data: statePage("ar", OFFICIALS_FIXTURE, state, TODAY),
    });
    const filter = await screen.findByLabelText(/Find your county/);
    await fireEvent.input(filter, { target: { value: "elm s" } });
    expect(screen.getByRole("link", { name: "Elm Springs" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Elm County" })).toBeNull();
    await fireEvent.input(filter, { target: { value: "quiet" } });
    expect(text()).toContain("have not found its officials yet");
    await fireEvent.input(filter, { target: { value: "zzz" } });
    expect(text()).toContain("No place in our Arkansas list matches “zzz”");
  });
});

describe("PlaceOfficials", () => {
  const county = STATE_FIXTURE.jurisdictions.find(
    ({ slug }) => slug === "elm-county",
  )!;

  it("lists officials with callable numbers and gathers the gaps", () => {
    render(PlaceOfficials, { data: placePage(county, state, TODAY) });
    expect(
      screen
        .getByRole("link", { name: "Call Cody County, 479-555-0101" })
        .getAttribute("href"),
    ).toBe("tel:+14795550101");
    expect(
      screen.getByRole("heading", { name: "Not listed here yet" }),
    ).toBeTruthy();
    expect(text()).toContain("Constables. We have not collected these yet.");
    expect(screen.queryByTestId("terms-ended")).toBeNull();
  });

  it("warns after the year-end turnover", async () => {
    vi.setSystemTime(new Date("2027-01-05T17:00:00Z"));
    render(PlaceOfficials, { data: placePage(county, state, TODAY) });
    await waitFor(() =>
      expect(screen.getByTestId("terms-ended").textContent).toMatch(
        /All the terms listed here have\s+ended/,
      ),
    );
  });
});
