import { describe, expect, it } from "vitest";
import { defaultFilters } from "../../../../lib/stores/filterState.svelte";
import {
  filterSections,
  filterTests,
  metadataIssuesFor,
  shownValues,
  type FilterContext,
  type FilterState,
} from "../../../../lib/utils/sidebar/sidebarFilters";
import type { FilterScope, ScopeRows } from "../../../../lib/utils/sidebar/sidebarShared";
import {
  catalogRow,
  collection,
  filterContext,
  mediaItem,
  tmdbRow,
} from "../../../helpers/fixtures";

type Patch = Partial<FilterState>;

/** Whether the filters keep *row*. */
function judge<S extends FilterScope>(
  context: FilterContext<S>,
  patch: Patch,
  row: ScopeRows[S],
): boolean {
  return filterTests({ ...defaultFilters(), ...patch }, context).every((test) => test(row));
}

/** Expect each patch to keep the first row, drop the second and count as one filter. */
function expectApart<S extends FilterScope>(
  context: FilterContext<S>,
  patch: Patch,
  kept: ScopeRows[S],
  dropped: ScopeRows[S],
) {
  expect(judge(context, patch, kept)).toBe(true);
  expect(judge(context, patch, dropped)).toBe(false);
  expect(filterTests({ ...defaultFilters(), ...patch }, context)).toHaveLength(1);
}

type Title = Parameters<typeof mediaItem>[0];
type Collection = Parameters<typeof collection>[0];
type Entry = Parameters<typeof catalogRow>[0];

const selections = {
  poster: "matching",
  background: "matching",
  season_posters: null,
  theme: "matching",
} as const;

describe("what a filter keeps", () => {
  it.each<[patch: Patch, kept: Title, dropped: Title]>([
    [{ monitored: "monitored" }, {}, { monitored: false }],
    [{ monitored: "unmonitored" }, { monitored: false }, {}],
    [{ art: "complete" }, { art_status: "complete" }, { art_status: "partial" }],
    [{ art: "incomplete" }, { art_status: "partial" }, { art_status: "complete" }],
    [
      { theme: "complete" },
      { assets: { theme: { status: "complete" } } },
      { assets: { theme: { status: "partial" } } },
    ],
    [
      { seasonPosters: "incomplete" },
      { season_posters_status: "partial" },
      { season_posters_status: "complete" },
    ],
    [{ overtureDb: "complete" }, { catalog_complete: true }, { catalog_complete: false }],
    [{ themerrDb: "incomplete" }, { catalog_themerrdb: false }, { catalog_themerrdb: true }],
    [{ aspectRatio: "incorrect" }, { has_incorrect_aspect_ratio: true }, {}],
    // Items the server removed are never listed, so only unlinked items are missing.
    [{ mediaServer: "missing" }, { server_item_id: null }, { server_item_id: "srv-1" }],
    [
      { catalogTheme: "different" },
      { catalog_selections: { ...selections, theme: "different" } },
      { catalog_selections: { ...selections, theme: "matching" } },
    ],
    // A title without an entry has nothing to compare.
    [
      { catalogSeasonPosters: "different" },
      { catalog_selections: { ...selections, season_posters: "different" } },
      { catalog_selections: null },
    ],
    [{ libraryIds: ["movies"] }, { library_id: "movies" }, { library_id: "shows" }],
    [{ collectionId: 7 }, { id: 2 }, { id: 1 }],
    // Bounds are inclusive, and an unknown value is never within them.
    [
      { resolution: { artType: "poster", min: 1000, max: null } },
      { assets: { poster: { width: 1000 } } },
      { assets: { poster: { width: 999 }, background: { width: 3840 } } },
    ],
    [
      { resolution: { artType: "background", min: 1, max: 4000 } },
      { assets: { background: { width: 3840 } } },
      { assets: { poster: { width: 2000 } } },
    ],
    [
      { resolution: { artType: "any", min: null, max: 500 } },
      { season_posters_width: 400 },
      { season_posters_width: 1000 },
    ],
    [
      { artSource: { artType: "poster", sources: ["plex", "tpdb"] } },
      { assets: { poster: { source: "tpdb" } } },
      { assets: { background: { source: "plex" } } },
    ],
    [
      { artSource: { artType: "season_posters", sources: ["tmdb"] } },
      { season_posters_sources: ["fanart", "tmdb"] },
      { assets: { poster: { source: "tmdb" } } },
    ],
    [
      { themeLength: { min: 120, max: 240 } },
      { assets: { theme: { duration: 240 } } },
      { assets: { theme: { youtube_duration: 200 } } },
    ],
    [
      { themeSources: ["embedded_id", "download"] },
      { assets: { theme: { youtube_id_source: "download" } } },
      {},
    ],
    [
      { metadataIssues: { flags: ["no_tmdb_id", "id_mismatch"], mode: "all" } },
      { metadata_issues: ["id_mismatch", "no_tmdb_id"] },
      { metadata_issues: ["no_tmdb_id"] },
    ],
    [
      { metadataIssues: { flags: ["no_tmdb_id", "id_mismatch"], mode: "any" } },
      { metadata_issues: ["id_mismatch"] },
      { metadata_issues: ["no_local_path"] },
    ],
  ])("tells titles apart by %j", (patch, kept, dropped) => {
    const context = filterContext("library", { tab: "show", members: new Set([2]) });
    expectApart(context, patch, mediaItem(kept), mediaItem(dropped));
  });

  it.each<[patch: Patch, kept: Collection, dropped: Collection]>([
    [{ monitored: "monitored" }, { monitored: true }, { monitored: false }],
    [{ mediaServer: "missing" }, { withheld: true }, {}],
    [{ collectionSync: "failed" }, { managed: true, sync_failed: true }, { managed: true }],
    // Only collections with criteria sync.
    [{ collectionSync: "synced" }, { managed: true }, { managed: false }],
    [{ collectionSize: "empty" }, { child_count: 0 }, { child_count: 1 }],
    [{ collectionSize: "below_minimum" }, { below_minimum: true }, { below_minimum: false }],
    [{ collectionMembers: "managed" }, { managed: true }, { managed: false }],
    [{ collectionKind: "smart" }, { kind: "smart" }, { kind: "regular" }],
    [{ collectionOrigin: "set" }, { generated_value: "1990s" }, {}],
    [{ collectionHolds: "show" }, { media_types: ["show"] }, { media_types: ["movie", "show"] }],
    [{ collectionHolds: "both" }, { media_types: ["movie", "show"] }, { media_types: ["show"] }],
    [
      { catalogPoster: "matching" },
      { catalog_selections: { ...selections, poster: "matching" } },
      { catalog_selections: { ...selections, poster: "different" } },
    ],
    [{ libraryIds: ["library-2"] }, { library_ids: ["library-2"] }, { library_ids: ["library-1"] }],
    [
      { resolution: { artType: "any", min: null, max: 600 } },
      { assets: { poster: { width: 500 } } },
      { assets: { poster: { width: 2000 } } },
    ],
    [
      { artSource: { artType: "any", sources: ["tmdb"] } },
      { assets: { poster: { source: "tmdb" } } },
      {},
    ],
  ])("tells collections apart by %j", (patch, kept, dropped) => {
    expectApart(filterContext("collections"), patch, collection(kept), collection(dropped));
  });

  it.each<[keyof FilterState, Entry]>([
    ["hasPoster", { poster_url: "poster" }],
    ["hasBackground", { background_url: "background" }],
    ["hasSeasonPosters", { season_posters: 1 }],
    ["hasOverturedbTheme", { youtube_id_overturedb: "abcDEF123_4" }],
    ["hasThemerrdbTheme", { youtube_id_themerrdb: "themerr12345" }],
    ["hasDraft", { has_draft: true }],
    ["inLibrary", { library_item_id: 2 }],
    ["inLibrary", { library_collection_id: 1 }],
  ])("tells catalog entries apart by %s", (key, held) => {
    const context = filterContext("overturedb", { tab: "show" });
    const [present, missing] = [catalogRow(held), catalogRow()];
    expectApart(context, { [key]: "present" }, present, missing);
    expectApart(context, { [key]: "missing" }, missing, present);
  });

  it("tells TMDB results apart by the lists that hold them", () => {
    const context = filterContext("tmdb");
    const [stored, listed] = [tmdbRow({ in_library: true }), tmdbRow({ in_overturedb: true })];
    expectApart(context, { inLibrary: "present" }, stored, listed);
    expectApart(context, { inOverturedb: "missing" }, stored, listed);
  });

  it("applies a saved filter's own test, and counts it before that is known", () => {
    const patch = { customFilter: 4 };
    const context = filterContext("library", { customFilter: (item) => item.id === 2 });
    expectApart(context, patch, mediaItem({ id: 2 }), mediaItem({ id: 1 }));
    expect(judge({ ...context, customFilter: null }, patch, mediaItem())).toBe(true);
    expect(filterTests({ ...defaultFilters(), ...patch }, filterContext("library"))).toHaveLength(
      1,
    );
  });
});

describe("the filters a list has", () => {
  const sections = (context: FilterContext) =>
    filterSections(context).map(({ group, values, choices }) => [group, ...values, ...choices]);

  it("places them by section, those that hold a value first", () => {
    expect(sections(filterContext("library", { tab: "show" }))).toEqual([
      [
        "status",
        "monitored",
        "art",
        "seasonPosters",
        "theme",
        "overtureDb",
        "themerrDb",
        "aspectRatio",
        "mediaServer",
      ],
      [
        "art",
        "resolution",
        "artSource",
        "catalogPoster",
        "catalogBackground",
        "catalogSeasonPosters",
      ],
      ["theme", "themeLength", "themeSources", "catalogTheme"],
    ]);
    expect(sections(filterContext("collections"))).toEqual([
      [
        "status",
        "monitored",
        "art",
        "theme",
        "overtureDb",
        "themerrDb",
        "aspectRatio",
        "mediaServer",
        "collectionSync",
        "collectionSize",
        "collectionMembers",
        "collectionKind",
        "collectionOrigin",
        "collectionHolds",
      ],
      ["art", "resolution", "artSource", "catalogPoster", "catalogBackground"],
      ["theme", "themeLength", "catalogTheme"],
    ]);
    expect(sections(filterContext("overturedb"))).toEqual([
      [
        "status",
        "hasPoster",
        "hasBackground",
        "hasOverturedbTheme",
        "hasThemerrdbTheme",
        "hasDraft",
        "inLibrary",
      ],
    ]);
  });

  it.each([
    [{}, ["inLibrary", "inOverturedb"]],
    [{ catalogEnabled: false }, ["inLibrary"]],
    // A collection is looked up only in the list it is searched from.
    [{ mode: "collections" }, ["inLibrary"]],
    [{ mode: "collections", source: "overturedb" }, ["inOverturedb"]],
  ] as const)("asks where TMDB results are held, %j", (context, shown) => {
    expect(sections(filterContext("tmdb", context))).toEqual([["status", ...shown]]);
  });

  it("offers the metadata issues a list has the data for", () => {
    expect(metadataIssuesFor(filterContext("library", { tab: "show" }))).toContain("no_tvdb_id");
    const movies = metadataIssuesFor(filterContext("library"));
    expect(movies).not.toContain("no_tvdb_id");
    expect(movies).toContain("id_mismatch");
    expect(metadataIssuesFor(filterContext("library", { catalogEnabled: false }))).not.toContain(
      "id_mismatch",
    );
    expect(metadataIssuesFor(filterContext("collections"))).toEqual(["no_server_id", "no_tmdb_id"]);
  });

  it.each<[FilterContext, Patch]>([
    [filterContext("library"), { seasonPosters: "complete" }],
    [filterContext("library"), { collectionKind: "smart" }],
    [filterContext("library", { catalogEnabled: false }), { overtureDb: "complete" }],
    [filterContext("library", { catalogEnabled: false }), { catalogTheme: "matching" }],
    [
      filterContext("library", { catalogEnabled: false }),
      { metadataIssues: { flags: ["id_mismatch"], mode: "all" } },
    ],
    [filterContext("library", { hasServers: false }), { collectionId: 7 }],
    [filterContext("collections", { plex: false }), { collectionKind: "smart" }],
    [filterContext("collections"), { themeSources: ["download"] }],
    [filterContext("overturedb"), { hasSeasonPosters: "missing" }],
  ])("neither narrows a list by a filter it does not show nor counts it", (context, patch) => {
    expect(filterTests({ ...defaultFilters(), ...patch }, context)).toEqual([]);
  });

  it("offers a collection to filter by only where there can be one", () => {
    expect(shownValues(filterContext("library"))).toContain("collection");
    expect(shownValues(filterContext("library", { hasServers: false }))).not.toContain(
      "collection",
    );
  });
});
