import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  extractYouTubeId,
  formatThemeDuration,
  isYouTubeUrl,
  themeResults,
  buildThemeSearchQuery,
} from "../../../../lib/utils/themes/themeSearch";
import { themeSearchResult } from "../../../helpers/fixtures";

describe("themeSearch helpers", () => {
  it("formats durations consistently for theme result cards", () => {
    expect(formatThemeDuration(undefined)).toBe("");
    expect(formatThemeDuration(0)).toBe("");
    expect(formatThemeDuration(65)).toBe("1:05");
    expect(formatThemeDuration(3661.8)).toBe("61:01");
  });

  it("recognizes supported YouTube URL shapes and extracts video ids", () => {
    expect(isYouTubeUrl("https://www.youtube.com/watch?v=abc123_DEF0")).toBe(true);
    expect(isYouTubeUrl("https://youtu.be/abc123_DEF0")).toBe(true);
    expect(isYouTubeUrl("https://www.youtube.com/shorts/abc123_DEF0")).toBe(true);
    expect(isYouTubeUrl("https://example.com/watch?v=abc123_DEF0")).toBe(false);

    expect(extractYouTubeId("https://www.youtube.com/watch?v=abc123_DEF0")).toBe("abc123_DEF0");
    expect(extractYouTubeId("https://youtu.be/abc123_DEF0")).toBe("abc123_DEF0");
    expect(extractYouTubeId("not a youtube url")).toBeNull();
  });
});

const ID_CHARACTER = fc.stringMatching(/^[\w-]$/);
const VIDEO_ID = fc.string({ unit: ID_CHARACTER, minLength: 11, maxLength: 11 });

describe("YouTube links for any video ID", () => {
  it("reads the ID back from every link form it recognises", async () => {
    await fc.assert(
      fc.property(VIDEO_ID, (id) => {
        for (const url of [
          `https://youtu.be/${id}`,
          `https://www.youtube.com/watch?v=${id}`,
          `https://www.youtube.com/shorts/${id}`,
        ]) {
          expect(isYouTubeUrl(url)).toBe(true);
          expect(extractYouTubeId(url)).toBe(id);
        }
      }),
    );
  });

  it("finds no ID in a link whose ID is not 11 characters", async () => {
    await fc.assert(
      fc.property(
        fc
          .string({ unit: ID_CHARACTER, minLength: 1, maxLength: 20 })
          .filter((id) => id.length !== 11),
        (id) => {
          expect(extractYouTubeId(`https://www.youtube.com/watch?v=${id}`)).toBeNull();
        },
      ),
    );
  });
});

describe("buildThemeSearchQuery", () => {
  it("fills in the format, or searches for the title's theme without one", () => {
    const movie = { title: "Heat", year: 1995 };
    expect(buildThemeSearchQuery(movie, "{Title} {year} score")).toBe("Heat 1995 score");
    expect(buildThemeSearchQuery({ ...movie, year: null }, "{title} {year}")).toBe("Heat");
    expect(buildThemeSearchQuery(movie, "")).toBe("Heat theme");
  });
});

describe("themeResults", () => {
  const candidates = {
    title: "Heat",
    theme: { youtube_id: "current", youtube_title: "Main title", youtube_duration: 90 },
    overturedb: "overture",
    themerrdb: "themerr",
  };
  const plain = { channel: null, duration: null };

  it("lists the current theme, each database's pick, then the videos found", () => {
    const found = themeSearchResult({ id: "found", title: "Heat OST" });
    expect(themeResults(candidates, [found])).toEqual([
      { id: "current", title: "Main title", channel: null, duration: 90, sources: ["current"] },
      { id: "overture", title: "Heat Theme", ...plain, sources: ["overturedb"] },
      { id: "themerr", title: "Heat Theme", ...plain, sources: ["themerrdb"] },
      { ...found, sources: [] },
    ]);
  });

  it("lists a video once, with every source that names it", () => {
    const shared = { ...candidates, overturedb: "current", themerrdb: null };
    expect(themeResults(shared, [])).toEqual([
      expect.objectContaining({
        id: "current",
        title: "Main title",
        sources: ["current", "overturedb"],
      }),
    ]);
  });

  it("shows what YouTube says of a candidate, and what is stored where it says nothing", () => {
    const known = { id: "current", title: "Heat (Main Title)", channel: "Scores", duration: 91 };
    const silent = themeSearchResult({ id: "current", title: "" });
    const only = { ...candidates, overturedb: null, themerrdb: null };
    expect(themeResults(only, [known])).toEqual([{ ...known, sources: ["current"] }]);
    expect(themeResults(only, [known, silent])).toEqual([{ ...known, sources: ["current"] }]);
  });

  it("lists nothing for a subject without a theme", () => {
    const none = { title: "Heat", theme: null, overturedb: null, themerrdb: null };
    expect(themeResults(none, [])).toEqual([]);
    expect(themeResults(none, [themeSearchResult({ title: "" })])).toMatchObject([{ title: "" }]);
  });
});
