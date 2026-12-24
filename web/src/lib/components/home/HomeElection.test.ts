import { cleanup, render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import HomeElection from "./HomeElection.svelte";

function respond(body: unknown, ok = true) {
  const fetchMock = vi.fn(
    async () => ({ ok, json: async () => body }) as Response,
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("HomeElection", () => {
  it("links to results and shows the called count once loaded", async () => {
    respond({
      races: [
        { id: "a", status: "called" },
        { id: "b", status: "counting" },
        { id: "c", status: "certified" },
      ],
    });
    render(HomeElection);
    expect(
      screen.getByRole("link", { name: /See results/ }).getAttribute("href"),
    ).toBe("/results/");
    expect(await screen.findByText(/2\s+races have been called/)).toBeTruthy();
  });

  it("omits the count when the live file fails", async () => {
    const fetchMock = respond({}, false);
    render(HomeElection);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText(/been called/)).toBeNull();
  });
});
