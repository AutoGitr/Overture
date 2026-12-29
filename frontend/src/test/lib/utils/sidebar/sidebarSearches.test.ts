import { describe, expect, it } from "vitest";
import {
  searchDef,
  searchFieldOptions,
  type SidebarSearchField,
} from "../../../../lib/utils/sidebar/sidebarSearches";
import { catalogRow, collection, mediaItem } from "../../../helpers/fixtures";

describe("what a search finds", () => {
  const monkeys = mediaItem({
    title: "12 Monkeys",
    directors: ["Terry Gilliam"],
    studio: "Atlas",
    year: 1995,
    tmdb_id: 63,
    tvdb_id: 73_739,
    imdb_id: "tt0114746",
    assets: { theme: { youtube_id: "abcDEF123_4", youtube_title: "Main Title" } },
  });

  it.each<[field: SidebarSearchField, found: string[], missed: string[]]>([
    ["title", ["monk"], ["alien"]],
    ["director", ["gilliam"], ["scott"]],
    ["studio", ["atlas"], ["fox"]],
    ["year", ["1995", "199"], ["95"]],
    // IDs match whole, including from a pasted IMDb link.
    [
      "external_id",
      ["63", "73739", "TT0114746", "https://www.imdb.com/title/tt0114746/"],
      ["6", "null"],
    ],
    [
      "youtube",
      ["https://www.youtube.com/watch?v=abcDEF123_4", "abcdef123_4", "main"],
      ["https://youtu.be/zyxWVU987_6", "other"],
    ],
  ])("among titles by %s", (field, found, missed) => {
    const finds = (query: string) => searchDef(field)?.library?.(query)(monkeys);
    expect(found.map(finds)).toEqual(found.map(() => true));
    expect(missed.map(finds)).toEqual(missed.map(() => false));
  });

  it("among titles that lack the value", () => {
    const bare = mediaItem({ studio: null, year: null, tmdb_id: null });
    expect(searchDef("studio")?.library?.("null")(bare)).toBe(false);
    expect(searchDef("year")?.library?.("19")(bare)).toBe(false);
    expect(searchDef("external_id")?.library?.("null")(bare)).toBe(false);
    const show = mediaItem({ media_type: "show", directors: ["Terry Gilliam"] });
    expect(searchDef("director")?.library?.("gilliam")(show)).toBe(false);
  });

  it("among collections", () => {
    const saga = collection({
      title: "Saga",
      collection_group: "Franchises",
      tmdb_collection_id: 8091,
      assets: { theme: { youtube_id: "abcDEF123_4", youtube_title: "Main Title" } },
    });
    const finds = (field: SidebarSearchField, query: string) =>
      searchDef(field)?.collections?.(query)(saga);
    expect([finds("title", "sag"), finds("title", "8091"), finds("title", "80")]).toEqual([
      true,
      true,
      false,
    ]);
    expect([finds("group", "franch"), finds("group", "saga")]).toEqual([true, false]);
    expect([finds("youtube", "main"), finds("youtube", "nothing")]).toEqual([true, false]);
    // A collection without a TMDB ID is not found by an empty one.
    expect(searchDef("title")?.collections?.("8091")(collection({ title: "Cars" }))).toBe(false);
  });

  it("among catalog entries", () => {
    const entry = catalogRow({
      title: "Alien",
      tmdb_id: 348,
      youtube_id_overturedb: "abcDEF123_4",
      year: 1979,
    });
    const finds = (field: SidebarSearchField, query: string) =>
      searchDef(field)?.overturedb?.(query)(entry);
    expect([finds("title", "ali"), finds("external_id", "348")]).toEqual([true, true]);
    expect(finds("year", "19")).toBe(true);
    expect(searchDef("year")?.overturedb?.("19")({ ...entry, year: null })).toBe(false);
    // The catalog holds a theme's ID alone, so its title finds nothing.
    expect([finds("youtube", "abcDEF123_4"), finds("youtube", "main")]).toEqual([true, false]);
  });
});

describe("the searches a list has", () => {
  it("offers the director for movies alone", () => {
    const fields = (tab: "movie" | "show") =>
      searchFieldOptions("library", "items", tab, true).map((option) => option.value);
    expect(fields("movie")).toContain("director");
    expect(fields("show")).not.toContain("director");
    expect(searchDef("a field since removed")).toBeUndefined();
  });

  it("merges the collection title and TMDB ID search into one field", () => {
    const options = searchFieldOptions("library", "collections", "movie", false);
    expect(options.map((option) => option.label)).toEqual([
      "Title or TMDB collection ID",
      "Group",
      "YouTube link, ID or title",
    ]);
  });

  it.each([
    ["library", "items"],
    ["library", "collections"],
    ["overturedb", "items"],
    ["overturedb", "collections"],
  ] as const)("searches TMDB from %s %s, under its own heading", (source, mode) => {
    const tmdb = (configured: boolean) =>
      searchFieldOptions(source, mode, "movie", configured)
        .filter((option) => option.group === "TMDB")
        .map((option) => option.value);
    // A collection list finds collections, which only a title search finds.
    expect(tmdb(true)).toEqual(
      mode === "collections"
        ? ["tmdb"]
        : ["tmdb", "tmdbPerson", "tmdbCompany", "tmdbKeyword", "tmdbList"],
    );
    expect(tmdb(false)).toEqual([]);
  });
});
