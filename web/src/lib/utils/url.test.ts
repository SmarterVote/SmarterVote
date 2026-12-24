import { expect, it } from "vitest";
import { hostname } from "./url";

it("extracts a hostname without a leading www., and falls back on invalid input", () => {
  expect(hostname("https://www.example.com/report", "")).toBe("example.com");
  expect(hostname("not a url", "Source Link")).toBe("Source Link");
});
