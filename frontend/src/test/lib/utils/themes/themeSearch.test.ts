import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import {
  extractYouTubeId,
  formatThemeDuration,
  isYouTubeUrl,
  mergeThemeResults,
  themeCandidateVideoIds,
  youtubeEmbedUrl,
  youtubeShortUrl,
  buildThemeSearchQuery,
} from "../../../../lib/utils/themes/themeSearch";
import { mediaItem, themeSearchResult } from "../../../helpers/fixtures";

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

  it("builds consistent display and embed urls", () => {
    expect(youtubeShortUrl("abc123_DEF0")).toBe("https://youtu.be/abc123_DEF0");
    expect(youtubeEmbedUrl("abc123_DEF0")).toBe(
      "https://www.youtube-nocookie.com/embed/abc123_DEF0",
    );
  });

  describe("mergeThemeResults", () => {
    it("orders currently selected first, then OvertureDB, then ThemerrDB, then search results", () => {
      const item = mediaItem({
        title: "Alien",
        assets: {
          theme: {
            youtube_id: "selected_yt",
            youtube_title: "Alien Main Title",
            youtube_duration: 120,
          },
        },
      });
      const searchResults = [
        themeSearchResult({ id: "search_1", title: "Alien Ost 1" }),
        themeSearchResult({ id: "search_2", title: "Alien Ost 2" }),
      ];

      const merged = mergeThemeResults({
        title: item.title,
        theme: item.assets.theme,
        overtureDbId: "overture_yt",
        themerrDbId: "themerr_yt",
        searchResults,
      });

      expect(merged).toHaveLength(5);
      expect(merged[0]?.id).toBe("selected_yt");
      expect(merged[0]?.badges).toEqual([{ label: "Currently selected", variant: "success" }]);
      expect(merged[0]?.title).toBe("Alien Main Title");

      expect(merged[1]?.id).toBe("overture_yt");
      expect(merged[1]?.badges).toEqual([{ label: "OvertureDB", variant: "accent" }]);

      expect(merged[2]?.id).toBe("themerr_yt");
      expect(merged[2]?.badges).toEqual([{ label: "ThemerrDB", variant: "warning" }]);

      expect(merged[3]?.id).toBe("search_1");
      expect(merged[3]?.badges).toEqual([]);

      expect(merged[4]?.id).toBe("search_2");
      expect(merged[4]?.badges).toEqual([]);
    });

    it("deduplicates when OvertureDB matches currently selected video and combines badges", () => {
      const item = mediaItem({
        title: "Alien",
        assets: { theme: { youtube_id: "shared_yt", youtube_title: "Alien Theme" } },
      });

      const merged = mergeThemeResults({
        title: item.title,
        theme: item.assets.theme,
        overtureDbId: "shared_yt",
        themerrDbId: "themerr_yt",
      });

      expect(merged).toHaveLength(2);
      expect(merged[0]?.id).toBe("shared_yt");
      expect(merged[0]?.badges).toEqual([
        { label: "Currently selected", variant: "success" },
        { label: "OvertureDB", variant: "accent" },
      ]);
      expect(merged[1]?.id).toBe("themerr_yt");
      expect(merged[1]?.badges).toEqual([{ label: "ThemerrDB", variant: "warning" }]);
    });

    it("deduplicates search results that match existing selected or catalog themes and enriches metadata", () => {
      const item = mediaItem({ title: "Alien", assets: { theme: { youtube_id: "selected_yt" } } });
      const searchResults = [
        themeSearchResult({
          id: "overture_yt",
          title: "Alien (1979) Suite - High Quality",
          channel: "Soundtrack Masters",
          duration: 310,
        }),
        themeSearchResult({
          id: "selected_yt",
          title: "Alien Opening Credits",
          channel: "Fox Music",
          duration: 155,
        }),
        themeSearchResult({
          id: "search_unique",
          title: "Unique Result",
        }),
      ];

      const merged = mergeThemeResults({
        title: item.title,
        theme: item.assets.theme,
        overtureDbId: "overture_yt",
        searchResults,
      });

      expect(merged).toHaveLength(3);
      // Selected first
      expect(merged[0]?.id).toBe("selected_yt");
      expect(merged[0]?.title).toBe("Alien Opening Credits");
      expect(merged[0]?.channel).toBe("Fox Music");
      expect(merged[0]?.duration).toBe(155);
      expect(merged[0]?.badges).toEqual([{ label: "Currently selected", variant: "success" }]);

      // OvertureDB second
      expect(merged[1]?.id).toBe("overture_yt");
      expect(merged[1]?.title).toBe("Alien (1979) Suite - High Quality");
      expect(merged[1]?.channel).toBe("Soundtrack Masters");
      expect(merged[1]?.duration).toBe(310);
      expect(merged[1]?.badges).toEqual([{ label: "OvertureDB", variant: "accent" }]);

      // Unique search result third
      expect(merged[2]?.id).toBe("search_unique");
      expect(merged[2]?.badges).toEqual([]);
    });

    it("handles null or missing item and empty inputs gracefully", () => {
      const merged = mergeThemeResults({
        title: null,
        theme: null,
        overtureDbId: null,
        themerrDbId: null,
        searchResults: [],
      });
      expect(merged).toEqual([]);
    });
  });

  it("collects unique non-empty candidate YouTube IDs in order", () => {
    expect(
      themeCandidateVideoIds(
        null,
        undefined,
        "",
        " ".repeat(3),
        " abc123_DEF0 ",
        "xyz987_UVW1",
        "abc123_DEF0",
      ),
    ).toEqual(["abc123_DEF0", "xyz987_UVW1"]);
  });
});

describe("themeCandidateVideoIds", () => {
  it("keeps each video once, in order, without blanks or padding", () => {
    expect(themeCandidateVideoIds(" abc ", null, "def", undefined, "abc", "", "  ")).toEqual([
      "abc",
      "def",
    ]);
  });
});

const ID_CHARACTER = fc.stringMatching(/^[\w-]$/);
const VIDEO_ID = fc.string({ unit: ID_CHARACTER, minLength: 11, maxLength: 11 });

describe("YouTube links for any video ID", () => {
  it("reads the ID back from every link form it recognises", async () => {
    await fc.assert(
      fc.property(VIDEO_ID, (id) => {
        for (const url of [
          youtubeShortUrl(id),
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

describe("mergeThemeResults", () => {
  const pick = { youtube_id: "abcDEF123_4", youtube_title: "Main title", youtube_duration: 90 };

  it("keeps what a pick says where a search result of the same video says nothing", () => {
    const silent = themeSearchResult({
      id: pick.youtube_id,
      title: "",
      channel: null,
      duration: null,
      thumbnail: null,
      url: "",
    });
    expect(
      mergeThemeResults({ title: "Heat", theme: pick, searchResults: [silent] }),
    ).toMatchObject([{ title: "Main title", duration: 90, url: youtubeShortUrl(pick.youtube_id) }]);
  });

  it("fills a pick in from the search result of the same video", () => {
    const found = {
      title: "Heat (Main Title)",
      channel: "Scores",
      duration: 91,
      thumbnail: "https://i.test/t.jpg",
      url: "https://youtu.be/abcDEF123_4",
    };
    expect(
      mergeThemeResults({
        title: "Heat",
        theme: pick,
        searchResults: [themeSearchResult({ id: pick.youtube_id, ...found })],
      }),
    ).toMatchObject([found]);
  });

  it("leaves out results without a video", () => {
    expect(
      mergeThemeResults({
        title: "Heat",
        theme: null,
        searchResults: [themeSearchResult({ id: "" })],
      }),
    ).toEqual([]);
  });
});
