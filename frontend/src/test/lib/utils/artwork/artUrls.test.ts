import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { parseArtUrl } from "../../../../lib/utils/artwork/artUrls";

describe("parseArtUrl", () => {
  it("returns trimmed http(s) links unchanged for the backend to canonicalise", () => {
    expect(parseArtUrl("  https://image.tmdb.org/t/p/w342/art.jpg \n")).toBe(
      "https://image.tmdb.org/t/p/w342/art.jpg",
    );
    expect(parseArtUrl("https://theposterdb.com/poster/207889")).toBe(
      "https://theposterdb.com/poster/207889",
    );
  });

  it("rejects text and non-web schemes", () => {
    expect(parseArtUrl("")).toBeNull();
    expect(parseArtUrl("Alien (1979)")).toBeNull();
    expect(parseArtUrl("javascript:alert(1)")).toBeNull();
    expect(parseArtUrl("file:///etc/passwd")).toBeNull();
  });
});

describe("parseArtUrl for any pasted text", () => {
  it("returns null or the trimmed text, an http(s) URL that parses to itself", async () => {
    await fc.assert(
      fc.property(
        fc.oneof(
          fc.string(),
          fc.webUrl().map((url) => ` ${url}\n`),
        ),
        (text) => {
          const url = parseArtUrl(text);
          if (url === null) return;
          expect(url).toBe(text.trim());
          expect(["http:", "https:"]).toContain(new URL(url).protocol);
          expect(parseArtUrl(url)).toBe(url);
        },
      ),
    );
  });
});
