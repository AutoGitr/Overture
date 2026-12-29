import { describe, expect, it } from "vitest";
import {
  aspectDeviation,
  collectionGroupRows,
  normalizeSortPreference,
  sortCollectionGroups,
  sortMenu,
  defaultSort,
  sortBy,
  defaultSortDir,
  type SidebarSortField,
} from "../../../../lib/utils/sidebar/sidebarSorts";
import { collection, catalogRow, mediaSummary, tmdbRow } from "../../../helpers/fixtures";

describe("sidebar sort preferences", () => {
  it.each(["library", "collections", "overturedb"] as const)(
    "preserves every %s sort and rejects the others",
    (scope) => {
      for (const { value: field } of sortMenu(scope)) {
        expect(normalizeSortPreference({ field, dir: "desc" }, scope)).toEqual({
          field,
          dir: "desc",
        });
      }
      expect(normalizeSortPreference({ field: "child_count", dir: "desc" }, "library").field).toBe(
        "title",
      );
    },
  );

  it.each([null, [], "invalid", {}, { field: 42, dir: "sideways" }])(
    "defaults malformed preferences",
    (value) => {
      expect(normalizeSortPreference(value, "library")).toEqual({ field: "title", dir: "asc" });
    },
  );

  it("offers each list its own sort fields", () => {
    expect(sortMenu("overturedb").map((entry) => entry.value)).toEqual([
      "title",
      "year",
      "completeness",
      "has_draft",
      "in_library",
    ]);
    expect(sortMenu("collections").map((entry) => entry.value)).toContain("child_count");
    expect(sortMenu("library").map((entry) => entry.value)).not.toContain("child_count");
  });
});

describe("collection and group sorts", () => {
  const ids = (scope: Parameters<typeof sortMenu>[0], context?: Parameters<typeof sortMenu>[1]) =>
    sortMenu(scope, context).map((entry) => entry.value);

  it("offers collections only what they all have a value for", () => {
    expect(ids("collections", { plex: true })).toEqual([
      "title",
      "sort_title",
      "group",
      "home_order",
      "child_count",
      "server_added_at",
      "last_synced_at",
    ]);
  });

  it("drops what says nothing about the list shown", () => {
    expect(ids("collections", { inGroup: true })).not.toContain("group");
    expect(ids("collections", { plex: false })).not.toContain("home_order");
  });

  it("sorts groups by what their collections add up to", () => {
    expect(ids("groups")).toEqual([
      "title",
      "collection_count",
      "child_count",
      "server_added_at",
      "last_synced_at",
    ]);
    const rows = collectionGroupRows(
      ["Small", "Large", "Empty"],
      [
        collection({ id: 1, managed: true, collection_group: "Small", child_count: 1 }),
        collection({ id: 2, managed: true, collection_group: "Large", child_count: 4 }),
        collection({ id: 3, managed: true, collection_group: "Large", child_count: 5 }),
      ],
    );
    expect(rows.map((row) => [row.title, row.collections, row.items])).toEqual([
      ["Small", 1, 1],
      ["Large", 2, 9],
      ["Empty", 0, 0],
    ]);
    expect(sortCollectionGroups(rows, "child_count", "desc").map((row) => row.title)).toEqual([
      "Large",
      "Small",
      "Empty",
    ]);
    expect(sortCollectionGroups(rows, "title", "desc").map((row) => row.title)).toEqual([
      "Small",
      "Large",
      "Empty",
    ]);
  });
});

describe("sorting rows", () => {
  it("orders titles as the media server does, numbers by value", () => {
    const rows = [
      mediaSummary({ title: "The Matrix", sort_title: "Matrix" }),
      mediaSummary({ title: "Part 10" }),
      mediaSummary({ title: "part 2" }),
    ];
    const titles = (dir: "asc" | "desc") =>
      sortBy(rows, "library", "title", dir).map((row) => row.title);
    expect(titles("asc")).toEqual(["The Matrix", "part 2", "Part 10"]);
    expect(titles("desc")).toEqual(["Part 10", "part 2", "The Matrix"]);
  });

  it("keeps rows without a value last in both directions and breaks ties by title", () => {
    const rows = [
      mediaSummary({ title: "Missing B" }),
      mediaSummary({ title: "Old", year: 1980 }),
      mediaSummary({ title: "Missing A" }),
      mediaSummary({ title: "Tie B", year: 2000 }),
      mediaSummary({ title: "Tie A", year: 2000 }),
    ];
    const titles = (dir: "asc" | "desc") =>
      sortBy(rows, "library", "year", dir).map((row) => row.title);
    expect(titles("asc")).toEqual(["Old", "Tie A", "Tie B", "Missing A", "Missing B"]);
    expect(titles("desc")).toEqual(["Tie A", "Tie B", "Old", "Missing A", "Missing B"]);
  });

  it.each([
    [
      "poster_resolution",
      { assets: { poster: { width: 1000 } } },
      { assets: { poster: { width: 2000 } } },
    ],
    [
      "background_resolution",
      { assets: { background: { width: 1280 } } },
      { assets: { background: { width: 3840 } } },
    ],
    [
      "theme_length",
      { assets: { theme: { duration: 30 } } },
      { assets: { theme: { duration: 200 } } },
    ],
    [
      "last_synced_at",
      { last_synced_at: "2026-01-01T00:00:00Z" },
      { last_synced_at: "2026-05-01T00:00:00Z" },
    ],
    [
      "last_matched_at",
      { last_matched_at: "2025-12-31T23:00:00Z" },
      { last_matched_at: "2026-01-01T00:00:00Z" },
    ],
    [
      "server_added_at",
      { server_added_at: "2024-01-01T00:00:00Z" },
      { server_added_at: "2025-01-01T00:00:00Z" },
    ],
  ] as const)("sorts titles by %s", (field, lower, higher) => {
    const rows = [
      mediaSummary({ title: "Lower", ...lower }),
      mediaSummary({ title: "Unset" }),
      mediaSummary({ title: "Higher", ...higher }),
    ];
    const titles = (dir: "asc" | "desc") =>
      sortBy(rows, "library", field, dir).map((row) => row.title);
    expect(titles("desc")).toEqual(["Higher", "Lower", "Unset"]);
    expect(titles("asc")).toEqual(["Lower", "Higher", "Unset"]);
  });

  it("sorts collections by Home order, group, size and sort title", () => {
    const rows = [
      collection({ title: "B", home_order: 2, collection_group: "Studios", child_count: 3 }),
      collection({
        title: "A",
        home_order: null,
        collection_group: "Sagas",
        child_count: 9,
        sort_title: "02_A",
      }),
      collection({
        title: "C",
        home_order: 1,
        collection_group: "Westerns",
        child_count: 4,
        sort_title: "01_C",
      }),
    ];
    const titles = (field: SidebarSortField, dir: "asc" | "desc" = "asc") =>
      sortBy(rows, "collections", field, dir).map((row) => row.title);
    expect(titles("home_order")).toEqual(["C", "B", "A"]);
    expect(titles("group")).toEqual(["A", "B", "C"]);
    expect(titles("child_count", "desc")).toEqual(["A", "C", "B"]);
    expect(titles("sort_title").slice(0, 2)).toEqual(["C", "A"]);
  });

  it("sorts catalog entries by year, completeness, draft and library presence", () => {
    const rows = [
      catalogRow({ title: "Bare" }),
      catalogRow({
        title: "Full",
        poster_url: "p",
        background_url: "b",
        youtube_id_overturedb: "o",
        has_draft: true,
      }),
      catalogRow({ title: "Linked", poster_url: "p", library_item_id: 3, year: 2020 }),
    ];
    const titles = (field: SidebarSortField) =>
      sortBy(rows, "overturedb", field, "desc").map((row) => row.title);
    expect(titles("completeness")).toEqual(["Full", "Linked", "Bare"]);
    expect(titles("year")[0]).toBe("Linked");
    expect(titles("has_draft")[0]).toBe("Full");
    expect(titles("in_library")[0]).toBe("Linked");
  });

  it("keeps TMDB's order for its results, or sorts them by title or year", () => {
    expect(sortMenu("tmdb").map((entry) => entry.value)).toEqual(["relevance", "title", "year"]);
    const rows = [
      tmdbRow({ title: "Alien 3", year: 1992, rank: 0 }),
      tmdbRow({ title: "Alien", year: 1979, rank: 1 }),
      tmdbRow({ title: "Aliens", year: 1986, rank: 2 }),
    ];
    const titles = (field: SidebarSortField, dir: "asc" | "desc") =>
      sortBy(rows, "tmdb", field, dir).map((row) => row.title);
    expect(titles("relevance", "asc")).toEqual(["Alien 3", "Alien", "Aliens"]);
    expect(titles("title", "asc")).toEqual(["Alien", "Alien 3", "Aliens"]);
    expect(titles("year", "desc")).toEqual(["Alien 3", "Aliens", "Alien"]);
  });

  it("puts the poster furthest from its shape first, and unmeasured ones last", () => {
    expect(aspectDeviation(1000, 1500, "poster")).toBe(0);
    expect(aspectDeviation(null, 1500, "poster")).toBeNull();
    const rows = [
      mediaSummary({ title: "Exact", assets: { poster: { width: 1000, height: 1500 } } }),
      mediaSummary({ title: "Square", assets: { poster: { width: 1000, height: 1000 } } }),
      mediaSummary({ title: "Unmeasured" }),
      mediaSummary({ title: "Close", assets: { poster: { width: 1010, height: 1500 } } }),
    ];
    const dir = defaultSortDir("poster_aspect");
    expect(sortBy(rows, "library", "poster_aspect", dir).map((row) => row.title)).toEqual([
      "Square",
      "Close",
      "Exact",
      "Unmeasured",
    ]);
  });

  it("sorts a list without fields by title", () => {
    expect(defaultSort([])).toEqual({ field: "title", dir: "asc" });
  });

  it("starts names from A and measures from the largest", () => {
    expect(defaultSortDir("title")).toBe("asc");
    expect(defaultSortDir("year")).toBe("desc");
  });

  it("puts the background furthest from its shape first, and unmeasured ones last", () => {
    const rows = [
      mediaSummary({ id: 1, title: "None" }),
      mediaSummary({ id: 2, title: "Wide", assets: { background: { width: 1920, height: 1080 } } }),
      mediaSummary({ id: 3, title: "Tall", assets: { background: { width: 1000, height: 1500 } } }),
    ];
    expect(sortBy(rows, "library", "background_aspect", "desc").map((row) => row.title)).toEqual([
      "Tall",
      "Wide",
      "None",
    ]);
  });

  it("counts a show's season posters towards its entry's completeness", () => {
    const rows = [
      catalogRow({ title: "Bare", media_type: "show" }),
      catalogRow({ title: "Seasoned", media_type: "show", season_posters: 2 }),
    ];
    expect(sortBy(rows, "overturedb", "completeness", "desc")[0]?.title).toBe("Seasoned");
  });

  it("orders collections and their groups by when they were added and synced", () => {
    const rows = [
      collection({
        title: "Old",
        collection_group: "Films",
        server_added_at: "2025-01-01T00:00:00Z",
        last_rule_sync: "2026-02-01T00:00:00Z",
      }),
      collection({
        title: "New",
        collection_group: "Shows",
        server_added_at: "2026-01-01T00:00:00Z",
        last_rule_sync: "2026-01-01T00:00:00Z",
      }),
      collection({ title: "Newer", collection_group: "Shows", server_added_at: null }),
    ];
    const titles = (field: "server_added_at" | "last_synced_at") =>
      sortBy(rows, "collections", field, "desc").map((row) => row.title);
    expect(titles("server_added_at")).toEqual(["New", "Old", "Newer"]);
    expect(titles("last_synced_at")).toEqual(["Old", "New", "Newer"]);

    const groups = collectionGroupRows(["Films", "Shows"], rows);
    const order = (field: "server_added_at" | "last_synced_at" | "collection_count") =>
      sortCollectionGroups(groups, field, "desc").map((group) => group.title);
    expect(order("server_added_at")).toEqual(["Shows", "Films"]);
    expect(order("last_synced_at")).toEqual(["Films", "Shows"]);
    expect(order("collection_count")).toEqual(["Shows", "Films"]);
  });
});
