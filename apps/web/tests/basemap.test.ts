import { describe, expect, it } from "vitest";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { OPENFREEMAP_DARK, basemapStyle } from "../lib/basemap";

const root = join(__dirname, "..");
const sources = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
  const path = join(dir, name);
  return statSync(path).isDirectory() ? sources(path) : /\.tsx?$/.test(name) ? [path] : [];
});

describe("basemap", () => {
  it("is OpenFreeMap's dark style unless the offline demo kit names one", () => {
    expect(basemapStyle(undefined)).toBe(OPENFREEMAP_DARK);
    expect(basemapStyle("")).toBe(OPENFREEMAP_DARK);
    expect(basemapStyle("/offline/basemap/style.json")).toBe("/offline/basemap/style.json");
  });

  it("comes from lib/basemap for every map, so every map draws offline", () => {
    // A map that names its own tile server would stay blank (and log errors) with the network gone.
    const named = [...sources(join(root, "app")), ...sources(join(root, "components"))]
      .filter((f) => /openfreemap\.org|style:\s*["'`]https?:/.test(readFileSync(f, "utf8")))
      .map((f) => relative(root, f));
    expect(named).toEqual([]);
  });
});
