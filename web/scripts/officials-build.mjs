// Keeps the static build inside Cloudflare Pages' file limit.
//
// SvelteKit writes two files for every prerendered page with server data: the
// HTML and a __data.json used for client-side navigation. State and local
// officials can add thousands of pages, so pages under /officials/ ship the
// HTML alone. isDocumentOnlyPath in src/lib/officials/paths.ts makes every
// link to them a full page load, so the missing file is never requested.
import { existsSync, readdirSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";

/** Files allowed in one deployment on the Cloudflare Pages free plan. */
export const MAX_FILES = 20_000;
/** Say so in the build log well before the limit stops a deployment. */
export const WARN_FILES = 17_000;

/**
 * Delete the navigation data of every page below /officials/. The page at
 * /officials/ itself keeps its file, because the site header opens it without
 * a full page load.
 * @param {string} buildDir
 * @returns {number} files deleted
 */
export function dropOfficialsPageData(buildDir) {
  const root = join(buildDir, "officials");
  if (!existsSync(root)) return 0;
  let dropped = 0;
  for (const entry of readdirSync(root, {
    recursive: true,
    withFileTypes: true,
  })) {
    if (entry.name !== "__data.json" || entry.parentPath === root) continue;
    rmSync(join(entry.parentPath, entry.name));
    dropped++;
  }
  return dropped;
}

/**
 * @param {string} dir
 * @returns {number}
 */
export function countFiles(dir) {
  return readdirSync(dir, { recursive: true, withFileTypes: true }).filter(
    (entry) => entry.isFile(),
  ).length;
}

/**
 * Throws above the limit; returns a warning close to it, else null.
 * @param {number} total
 * @param {number} officials files under /officials/
 * @returns {string | null}
 */
export function checkFileCount(total, officials) {
  const format = (/** @type {number} */ n) => n.toLocaleString("en-US");
  const size = `The build has ${format(total)} files, ${format(officials)} of them officials pages. Cloudflare Pages accepts ${format(MAX_FILES)} per deployment on the free plan`;
  const remedy =
    "Remove a file from src/lib/officials/states/, or stop giving officials without research their own page (officialEntries in src/lib/officials/data.server.ts).";
  if (total > MAX_FILES)
    throw new Error(`${size}, so this one would be refused. ${remedy}`);
  return total > WARN_FILES
    ? `${size}; the next state may not fit. ${remedy}`
    : null;
}

/**
 * Runs after the adapter, like cspHeadersPlugin.
 * @param {{ outDir?: string }} [options]
 * @returns {import("vite").Plugin}
 */
export function officialsBuildPlugin({ outDir = "build" } = {}) {
  let isSsrBuild = false;
  let root = process.cwd();
  return {
    name: "smartervote-officials-build",
    apply: "build",
    configResolved(config) {
      isSsrBuild = Boolean(config.build.ssr);
      root = config.root;
    },
    closeBundle: {
      sequential: true,
      order: "post",
      handler() {
        const dir = resolve(root, outDir);
        if (!isSsrBuild || !existsSync(dir)) return;
        dropOfficialsPageData(dir);
        const officials = join(dir, "officials");
        const total = countFiles(dir);
        const count = existsSync(officials) ? countFiles(officials) : 0;
        const warning = checkFileCount(total, count);
        console.log(
          `Build output: ${total} files, ${count} under /officials/.`,
        );
        if (warning) console.warn(warning);
      },
    },
  };
}
