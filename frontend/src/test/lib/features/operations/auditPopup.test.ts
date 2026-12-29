import { describe, expect, it } from "vitest";
import { auditResult } from "../../../helpers/fixtures";
import { auditResultHref } from "../../../../lib/features/operations/auditPopup";

describe("auditResultHref", () => {
  it.each([
    [{ item_id: 7, art_type: "poster" }, "/movies/7-movie/art/poster"],
    [{ item_id: 7, art_type: "background" }, "/movies/7-movie/art/background"],
    [
      { item_id: 7, media_type: "show", season_id: 2, season_num: 0, art_type: "season_poster" },
      "/shows/7-movie/art/seasons/0",
    ],
    [{ item_id: 7, art_type: "theme", kind: "theme" }, "/movies/7-movie/themes"],
    [
      { item_id: null, media_type: null, collection_id: 3, art_type: "background" },
      "/collections/3-movie/art/background",
    ],
    [
      { item_id: null, media_type: null, collection_id: 3, art_type: "theme", kind: "theme" },
      "/collections/3-movie/themes",
    ],
    [{ item_id: 7, media_type: null }, null],
  ] as const)("links %o to %s", (result, href) => {
    expect(auditResultHref(auditResult({ media_type: "movie", title: "Movie", ...result }))).toBe(
      href,
    );
  });
});
