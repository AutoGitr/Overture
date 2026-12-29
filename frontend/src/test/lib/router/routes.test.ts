import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  goToCatalog,
  goToCatalogEntry,
  routedCatalogEntry,
  routeScope,
  goToCollection,
  closeCollection,
  goToCollectionsList,
  sidebarGroup,
  searchText,
  goToItem,
  goToLibrary,
  replaceWithItem,
  itemHref,
  collectionHref,
  routedCollectionView,
  navigate,
  navigationCount,
  route,
  routedCollectionId,
  routedItem,
  routedItemId,
  routedSlot,
  goToNewCollection,
  routedGroup,
  goToGroup,
  routedNewCollectionForm,
} from "../../../lib/router/routes";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { appSettings } from "../../helpers/fixtures";

const movie = { id: 42, title: "The Matrix", media_type: "movie" } as const;
const show = { id: 7, title: "Firefly", media_type: "show" } as const;
const tmdbMovie = { tmdb_id: 603, title: "The Matrix", media_type: "movie" } as const;

async function expectPath(pathname: string) {
  await vi.waitFor(() => expect(route.pathname).toBe(pathname));
}

describe("route helpers", () => {
  beforeEach(async () => {
    await navigate("/movies", { replace: true });
  });

  it.each([
    ["movie", "/movies"],
    ["show", "/shows"],
  ] as const)("open the %s library and its collections", async (tab, base) => {
    goToLibrary(tab === "movie" ? "show" : "movie");
    goToLibrary(tab);
    await expectPath(base);

    goToCollectionsList();
    await expectPath("/collections");
  });

  it("counts a navigation while the page being left still shows", async () => {
    const before = navigationCount();

    goToLibrary("show");

    expect(navigationCount()).toBe(before + 1);
    expect(route.pathname).toBe("/movies");
    await expectPath("/shows");
    expect(navigationCount()).toBe(before + 1);
  });

  it("closes a collection without leaving the group the sidebar is in", async () => {
    goToCollectionsList("Franchises");
    await vi.waitFor(() => expect(sidebarGroup()).toBe("Franchises"));
    goToCollection({ id: 12, title: "Star Wars" });
    await expectPath("/collections/12-star-wars");

    closeCollection();
    await expectPath("/collections");
    expect(sidebarGroup()).toBe("Franchises");
  });

  it("keeps a group and a TMDB search that read as numbers while a collection opens", async () => {
    await navigate("/collections", { search: { group: "2024", tmdb_query: "007" } });
    await vi.waitFor(() => expect(searchText("tmdb_query")).toBe("007"));
    goToCollection({ id: 12, title: "Star Wars" });
    await expectPath("/collections/12-star-wars");

    expect(sidebarGroup()).toBe("2024");
    expect(searchText("tmdb_query")).toBe("007");
  });

  it("open a collection by its id and title", async () => {
    goToCollection({ id: 12, title: "Star Wars: Saga" });
    await expectPath("/collections/12-star-wars-saga");

    goToCollection({ id: 3, title: "Alien" });
    await expectPath("/collections/3-alien");
  });

  it.each([
    [undefined, "/shows/7-firefly"],
    ["poster", "/shows/7-firefly/art/poster"],
    ["background", "/shows/7-firefly/art/background"],
    ["seasons", "/shows/7-firefly/art/seasons"],
    ["season:0", "/shows/7-firefly/art/seasons/0"],
    ["theme", "/shows/7-firefly/themes"],
  ] as const)("open an item on the slot %s", async (slot, pathname) => {
    await goToItem(show, slot);
    await expectPath(pathname);
    if (slot) expect(itemHref(show, slot)).toBe(pathname);
  });

  it.each([
    [undefined, "/collections/12-star-wars"],
    ["background", "/collections/12-star-wars/art/background"],
    ["theme", "/collections/12-star-wars/themes"],
  ] as const)("open a collection on %s", async (view, pathname) => {
    goToCollection({ id: 12, title: "Star Wars" }, view);
    await expectPath(pathname);
    expect(routedCollectionView()).toBe(view ?? "configure");
    expect(collectionHref({ id: 12, title: "Star Wars" }, view ?? "configure")).toBe(pathname);
  });

  it("open a TMDB title that is not stored yet by its TMDB ID", async () => {
    await goToItem(tmdbMovie);

    await expectPath("/movies/tmdb-603-the-matrix");
  });

  it("replace the current history entry when asked", async () => {
    const replaceState = vi.spyOn(history, "replaceState");
    const pushState = vi.spyOn(history, "pushState");

    replaceWithItem(movie, "poster");
    await expectPath("/movies/42-the-matrix/art/poster");

    expect(replaceState).toHaveBeenCalled();
    expect(pushState).not.toHaveBeenCalled();
  });

  it.each([
    ["/shows/7-firefly", "art", "poster"],
    ["/shows/7-firefly", "themes", "theme"],
    ["/shows/7-firefly/themes", "art", "theme"],
    ["/shows/7-firefly/art", "themes", "poster"],
    ["/shows/7-firefly/art/background", "themes", "background"],
    ["/shows/7-firefly/art/seasons", "art", "seasons"],
    ["/shows/7-firefly/art/seasons/3", "art", "season:3"],
  ] as const)("read the slot of %s with the %s workflow", async (pathname, workflow, slot) => {
    settingsState.load(appSettings({ workflow }));
    await navigate(pathname as "/shows");

    expect(routedSlot()).toBe(slot);
    expect(routedItem()).toEqual({ kind: "item", id: 7 });
    expect(routedItemId()).toBe(7);
  });

  it("read what the URL selects", async () => {
    await navigate("/movies/:itemSlug", { params: { itemSlug: "tmdb-603-the-matrix" } });
    expect(routedItem()).toEqual({ kind: "tmdb", tmdbId: 603 });
    expect(routedItemId()).toBeNull();
    expect(routedCollectionId()).toBeNull();

    goToCollection({ id: 12, title: "Action" });
    await expectPath("/collections/12-action");
    expect(routedCollectionId()).toBe(12);
    expect(routedItem()).toBeNull();
  });

  it("open a fresh form for each new collection, seeded with the franchise chosen", async () => {
    goToNewCollection();
    await expectPath("/collections/new");
    expect(route.search).toEqual({});
    const first = routedNewCollectionForm();

    goToNewCollection(10);
    await vi.waitFor(() => expect(route.search).toEqual({ tmdb_id: 10 }));
    const second = routedNewCollectionForm();
    expect(second).not.toBe(first);

    // The same address again is a fresh form too.
    goToNewCollection(10);
    await vi.waitFor(() => expect(routedNewCollectionForm()).not.toBe(second));
  });

  it("reads the group a URL opens, and none elsewhere", async () => {
    expect(routedGroup()).toBeNull();
    goToGroup("Films & more");
    await vi.waitFor(() => expect(routedGroup()).toBe("Films & more"));
    await navigate("/collections/groups/" as "/collections");
    expect(routedGroup()).toBeNull();
  });
});

describe("catalog routes", () => {
  it("derives all three sidebar dimensions from the URL", async () => {
    goToCatalog("movie", "collections");
    await expectPath("/overturedb/collections");
    expect(routeScope()).toEqual({ source: "overturedb", tab: "movie", mode: "collections" });
    expect(routedCatalogEntry()).toBeNull();
    goToCatalog("show");
    await expectPath("/overturedb/shows");
    expect(routeScope()).toEqual({ source: "overturedb", tab: "show", mode: "items" });
    goToCatalog("movie");
    await expectPath("/overturedb/movies");
  });
  it.each(["movie", "show", "collection"] as const)(
    "opens %s entries and art and theme tabs",
    async (media_type) => {
      const entry = { media_type, entry_key: "tmdb-10" };
      const base =
        media_type === "collection"
          ? "/overturedb/collections"
          : media_type === "show"
            ? "/overturedb/shows"
            : "/overturedb/movies";
      goToCatalogEntry(entry);
      await expectPath(`${base}/tmdb-10`);
      expect(routedCatalogEntry()).toEqual(entry);
      expect(routedItem()).toBeNull();
      goToCatalogEntry(entry, "theme");
      await expectPath(`${base}/tmdb-10/themes`);
      goToCatalogEntry(entry, "background");
      await expectPath(`${base}/tmdb-10/art/background`);
    },
  );
  it("drills into catalog season zero and accepts TVDB identities", async () => {
    goToCatalogEntry({ media_type: "show", entry_key: "tvdb-81189" }, "season:0");
    await expectPath("/overturedb/shows/tvdb-81189/art/seasons/0");
    expect(routedSlot()).toBe("season:0");
    expect(routedCatalogEntry()?.entry_key).toBe("tvdb-81189");
  });
  it.each([12, 345, 6789])("round-trips database collection ID %s", async (id) => {
    goToCollection({ id, title: "Star Wars" });
    await expectPath(`/collections/${id}-star-wars`);
    expect(routedCollectionId()).toBe(id);
  });
});
