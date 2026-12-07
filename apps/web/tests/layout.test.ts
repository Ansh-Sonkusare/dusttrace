import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const web = fileURLToPath(new URL("..", import.meta.url));
const pages = (dir: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
  e.isDirectory() ? pages(join(dir, e.name)) : e.name.endsWith(".tsx") ? [join(dir, e.name)] : []);

describe("pages on a phone", () => {
  it("put every table in a box that scrolls on its own, so no page gets wider than a 390 px screen", () => {
    const loose: string[] = [];
    for (const f of [...pages(join(web, "app")), ...pages(join(web, "components"))]) {
      const src = readFileSync(f, "utf8");
      for (const m of src.matchAll(/<table\b/g)) {
        const before = src.slice(0, m.index).trimEnd();
        const parent = before.slice(before.lastIndexOf("<"));
        if (!/^<div className="[^"]*\bscroll-x\b[^"]*">$/.test(parent)) {
          loose.push(`${f.slice(web.length)}:${src.slice(0, m.index).split("\n").length}`);
        }
      }
    }
    expect(loose).toEqual([]);
  });

  it("lets a scroll-x box scroll sideways", () => {
    expect(readFileSync(join(web, "app/globals.css"), "utf8")).toMatch(/\.scroll-x \{ overflow-x: auto; \}/);
  });

  it("wraps a list item's head row, so a rank with a Dust Score pill fits on Inspect", () => {
    const rule = readFileSync(join(web, "app/globals.css"), "utf8").match(/^\.item \.hd \{[^}]*\}/m)?.[0] ?? "";
    expect(rule).toMatch(/flex-wrap: wrap/);
  });
});
