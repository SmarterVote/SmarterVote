import { describe, expect, it } from "vitest";
import {
  documentLink,
  isDocumentOnlyPath,
  officialPath,
  placePath,
  statePath,
} from "./paths";

describe("official page paths", () => {
  it("uses lower case codes and trailing slashes", () => {
    expect(statePath("AR")).toBe("/officials/state/ar/");
    expect(placePath("AR", "elm-county")).toBe(
      "/officials/state/ar/elm-county/",
    );
  });

  it("marks everything below /officials/ as a full page load", () => {
    for (const path of [
      officialPath("jane-doe"),
      statePath("ar"),
      placePath("ar", "elm-county"),
    ]) {
      expect(isDocumentOnlyPath(path)).toBe(true);
      expect(documentLink(path)).toEqual({
        href: path,
        "data-sveltekit-reload": "",
      });
    }
    expect(isDocumentOnlyPath("/officials/")).toBe(false);
    expect(isDocumentOnlyPath("/elections/")).toBe(false);
  });
});
