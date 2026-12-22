import { expect, it } from "vitest";
import { pageviewsByRace } from "./raceTraffic";

it("sums a race's pages and survives a malformed path", () => {
  const totals = pageviewsByRace([
    { name: "/races/ga-senate-2026", pageviews: 3 },
    { name: "/races/ga-senate-2026/jane-doe?x=1", pageviews: 2 },
    { name: "/races/bad%E0%A4%A", pageviews: 1 },
    { name: "/about", pageviews: 9 },
  ]);
  expect([...totals]).toEqual([
    ["ga-senate-2026", 5],
    ["bad%E0%A4%A", 1],
  ]);
});
