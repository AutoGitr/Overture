import { collection, mediaSummary } from "../../../helpers/fixtures";
import { defaultFilters } from "../../../../lib/stores/filterState.svelte";
import { describe, expect, it } from "vitest";
import {
  catalogFilterCount,
  defaultCatalogFilters,
  collectionPredicates,
  libraryPredicates,
  type FilterState,
} from "../../../../lib/utils/sidebar/sidebarFilters";

describe("catalog filter count", () => {
  it("counts the filters that narrow the list, season posters only for shows", () => {
    const filters = {
      ...defaultCatalogFilters(),
      poster: "present",
      seasonPosters: "missing",
    } as const;
    expect(catalogFilterCount(defaultCatalogFilters(), "show")).toBe(0);
    expect(catalogFilterCount(filters, "show")).toBe(2);
    expect(catalogFilterCount(filters, "movie")).toBe(1);
  });
});

describe("the filters of each list", () => {
  const libraryKeeps = (
    patch: Partial<FilterState>,
    item: Parameters<typeof mediaSummary>[0],
  ): boolean =>
    libraryPredicates({ ...defaultFilters(), ...patch }, true).every((test) =>
      test({ ...mediaSummary(item), library_ids: item?.library_ids ?? [] }),
    );
  const collectionsKeep = (
    patch: Partial<FilterState>,
    row: Parameters<typeof collection>[0],
  ): boolean =>
    collectionPredicates({ ...defaultFilters(), ...patch }, true).every((test) =>
      test(collection(row)),
    );

  it.each<
    [Partial<FilterState>, Parameters<typeof mediaSummary>[0], Parameters<typeof mediaSummary>[0]]
  >([
    [{ libraryIds: ["movies"] }, { library_ids: ["movies"] }, { library_ids: ["shows"] }],
    [{ overtureDb: "complete" }, { catalog_complete: true }, { catalog_complete: false }],
  ])("keep the titles %j asks for", (patch, kept, dropped) => {
    expect(libraryKeeps(patch, kept)).toBe(true);
    expect(libraryKeeps(patch, dropped)).toBe(false);
  });

  it.each<
    [Partial<FilterState>, Parameters<typeof collection>[0], Parameters<typeof collection>[0]]
  >([
    [{ monitored: "monitored" }, { monitored: true }, { monitored: false }],
    [{ collectionHolds: "show" }, { media_types: ["show"] }, { media_types: ["movie"] }],
    [{ collectionHolds: "both" }, { media_types: ["movie", "show"] }, { media_types: ["show"] }],
    [{ themerrDb: "complete" }, { catalog_themerrdb: true }, { catalog_themerrdb: false }],
    [{ collectionSize: "below_minimum" }, { below_minimum: true }, { below_minimum: false }],
    [{ collectionSize: "empty" }, { child_count: 0 }, { child_count: 1 }],
    [
      { artSource: { sources: ["tmdb"], artType: "any" } },
      { assets: { poster: { source: "tmdb" } } },
      {},
    ],
    [
      { resolution: { min: 2000, max: null, artType: "any" } },
      { assets: { background: { width: 3840 } } },
      { assets: { background: { width: 1280 } } },
    ],
  ])("keep the collections %j asks for", (patch, kept, dropped) => {
    expect(collectionsKeep(patch, kept)).toBe(true);
    expect(collectionsKeep(patch, dropped)).toBe(false);
  });
});
