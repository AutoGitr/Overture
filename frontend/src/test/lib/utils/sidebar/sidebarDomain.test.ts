import { describe, expect, it } from "vitest";
import { defaultFilters } from "../../../../lib/stores/filterState.svelte";
import { arrange } from "../../../../lib/utils/sidebar/sidebarDomain";
import { filterContext, mediaItem, tmdbRow } from "../../../helpers/fixtures";

describe("arranging a list", () => {
  const items = [
    mediaItem({ id: 1, title: "Heat", studio: "Regency" }),
    mediaItem({ id: 2, title: "Alien", studio: "Brandywine" }),
    mediaItem({ id: 3, title: "Aliens", studio: "Brandywine", monitored: false }),
  ];
  const options = {
    context: filterContext("library"),
    filters: defaultFilters(),
    searchQuery: "",
    searchField: "title",
    sort: { field: "title", dir: "asc" },
  } as const;
  const titles = (patch: Partial<Parameters<typeof arrange<"library", (typeof items)[0]>>[1]>) =>
    arrange(items, { ...options, ...patch }).map((item) => item.title);

  it("keeps what the filters and the search both keep, sorted", () => {
    expect(titles({})).toEqual(["Alien", "Aliens", "Heat"]);
    expect(titles({ sort: { field: "title", dir: "desc" } })).toEqual(["Heat", "Aliens", "Alien"]);
    const filters = { ...defaultFilters(), monitored: "monitored" };
    expect(titles({ filters })).toEqual(["Alien", "Heat"]);
    expect(titles({ filters, searchField: "studio", searchQuery: " BRANDY " })).toEqual(["Alien"]);
  });

  it("ignores a search the list has no field for, as TMDB is searched on the server", () => {
    expect(titles({ searchField: "tmdb", searchQuery: "Heat" })).toHaveLength(3);
    const results = [
      tmdbRow({ title: "Alien 3", rank: 0 }),
      tmdbRow({ title: "Alien", rank: 1, in_library: true }),
    ];
    const listed = arrange(results, {
      ...options,
      context: filterContext("tmdb"),
      searchQuery: "ripley",
      sort: { field: "relevance", dir: "asc" },
    });
    expect(listed).toEqual(results);
  });
});
