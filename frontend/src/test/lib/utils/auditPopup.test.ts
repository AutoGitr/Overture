import { describe, expect, it } from "vitest";
import { auditResult } from "../../helpers/fixtures";
import type { SelectableAuditResult } from "../../../lib/stores/auditState.svelte";
import {
  auditResultHref,
  auditRowKey,
  selectedArtAuditResults,
  selectedThemeAuditResults,
} from "../../../lib/utils/auditPopup";

function artResult(overrides: Partial<SelectableAuditResult> = {}): SelectableAuditResult {
  return {
    ...auditResult(),
    kind: "art",
    server_id: 1,
    item_id: 1,
    season_id: null,
    art_type: "poster",
    title: "Movie",
    status: "phash_mismatch",
    selected: true,
    refreshed: false,
    ...overrides,
  };
}

function themeResult(overrides: Partial<SelectableAuditResult> = {}): SelectableAuditResult {
  return {
    ...auditResult(),
    kind: "theme",
    server_id: 1,
    item_id: 1,
    art_type: "theme",
    server_item_id: "server-1",
    theme_id: "theme-1",
    title: "Movie",
    status: "theme_mismatch",
    selected: true,
    refreshed: false,
    ...overrides,
  };
}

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
    expect(auditResultHref(artResult(result))).toBe(href);
  });
});

describe("selectedArtAuditResults", () => {
  it("keeps only selected, not-yet-refreshed art results", () => {
    const results = [
      artResult(),
      artResult({ selected: false }),
      artResult({ refreshed: true }),
      themeResult(),
    ];
    expect(selectedArtAuditResults(results)).toEqual([results[0]]);
  });
});

describe("selectedThemeAuditResults", () => {
  it("keeps only selected, not-yet-refreshed theme results with a known server item", () => {
    const results = [
      themeResult(),
      themeResult({ selected: false }),
      themeResult({ refreshed: true }),
      themeResult({ server_item_id: "" }),
      themeResult({ status: "theme_unknown" }),
      artResult(),
    ];
    expect(selectedThemeAuditResults(results)).toEqual([results[0]]);
  });
});

describe("auditRowKey", () => {
  it("keys art rows by item, season, art type and server", () => {
    expect(auditRowKey(artResult({ season_id: 2 }))).toBe("art:1:2:poster:1");
    expect(auditRowKey(artResult())).toBe("art:1::poster:1");
    expect(auditRowKey(artResult({ server_id: 2 }))).toBe("art:1::poster:2");
  });

  it("keys theme rows by item, server item, server theme and server", () => {
    expect(auditRowKey(themeResult())).toBe("theme:1:server-1:theme-1:1");
    expect(auditRowKey(themeResult({ server_item_id: null, theme_id: null }))).toBe("theme:1:::1");
  });

  it("keys collection rows before theme rows so collection themes align with backend keys", () => {
    expect(auditRowKey(themeResult({ item_id: null, collection_id: 4 }))).toBe(
      "collection:4:theme:1",
    );
  });
});
