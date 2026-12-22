import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  MAX_FILES,
  WARN_FILES,
  checkFileCount,
  countFiles,
  dropOfficialsPageData,
} from "../../../scripts/officials-build.mjs";

let dir = "";
afterEach(() => {
  if (dir) rmSync(dir, { recursive: true });
  dir = "";
});

function build(files: string[]): string {
  dir = mkdtempSync(join(tmpdir(), "officials-build-"));
  for (const file of files) {
    mkdirSync(dirname(join(dir, file)), { recursive: true });
    writeFileSync(join(dir, file), "x");
  }
  return dir;
}

describe("officials build step", () => {
  it("drops navigation data below /officials/ and nowhere else", () => {
    const root = build([
      "officials/index.html",
      "officials/__data.json",
      "officials/jane-doe/index.html",
      "officials/jane-doe/__data.json",
      "officials/state/ar/elm-county/index.html",
      "officials/state/ar/elm-county/__data.json",
      "races/x/__data.json",
    ]);
    expect(dropOfficialsPageData(root)).toBe(2);
    expect(countFiles(root)).toBe(5);
    expect(existsSync(join(root, "officials/__data.json"))).toBe(true);
    expect(existsSync(join(root, "races/x/__data.json"))).toBe(true);
    expect(
      existsSync(join(root, "officials/state/ar/elm-county/index.html")),
    ).toBe(true);
  });

  it("does nothing in a build without officials", () => {
    expect(dropOfficialsPageData(build(["index.html"]))).toBe(0);
  });

  it("stops a build that Cloudflare would refuse, and says what to do", () => {
    expect(checkFileCount(WARN_FILES, 100)).toBeNull();
    expect(checkFileCount(WARN_FILES + 1, 9000)).toMatch(
      /17,001 files, 9,000 of them officials pages.*next state may not fit/,
    );
    expect(() => checkFileCount(MAX_FILES + 1, 12000)).toThrow(
      /20,001 files.*src\/lib\/officials\/states\//,
    );
  });
});
