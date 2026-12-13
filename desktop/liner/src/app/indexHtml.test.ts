import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// A remote <link rel="stylesheet"> in the head blocks the first paint. On a
// slow connection the Google Fonts sheet held the Music shell for ~7 seconds,
// so display fonts now load after the first render from main.tsx.
describe("index.html", () => {
  it("has no render-blocking remote stylesheet", () => {
    const html = readFileSync(
      path.resolve(process.cwd(), "index.html"),
      "utf8",
    );
    const links = html.match(/<link\b[^>]*>/gi) ?? [];

    for (const tag of links) {
      const remote = /href=["']https?:\/\//i.test(tag);
      const stylesheet = /rel=["']stylesheet["']/i.test(tag);
      expect(remote && stylesheet).toBe(false);
    }
  });
});
