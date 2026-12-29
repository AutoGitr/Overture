import { QueryObserver } from "@tanstack/svelte-query";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import {
  getItemOptions,
  getCatalogEntryOptions,
  getSeasonsOptions,
  getTmdbItemOptions,
  getTmdbCollectionOptions,
  listCollectionsOptions,
  listItemsOptions,
  listCatalogEntriesOptions,
  searchTmdbOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { client } from "../../../generated/rest/client.gen";
import type { MediaItemListResponse, MediaItemRead } from "../../../generated/rest/types.gen";
import {
  findCachedLibraryItem,
  invalidateSeasons,
  storeCatalogDetail,
  removeLibraryItems,
  setLibraryItemsMonitored,
  upsertLibraryItem,
  invalidateCollectionLinks,
  invalidateReconnectData,
} from "../../../lib/rest/cache";
import { queryClient } from "../../../lib/rest/queryClient";
import { mockFetch } from "../../helpers/fetch";
import {
  season as fixtureSeason,
  mediaItem,
  catalogDetail,
  catalogEntry,
  tmdbPreview,
} from "../../helpers/fixtures";

const movie = mediaItem({
  id: 1,
  title: "Alien",
  media_type: "movie",
});

const show = mediaItem({
  id: 2,
  title: "Twin Peaks",
  media_type: "show",
});

const movieKey = listItemsOptions({ query: { media_type: "movie" } }).queryKey;
const showKey = listItemsOptions({ query: { media_type: "show" } }).queryKey;

function seedLibrary(movies: MediaItemRead[] = [], shows: MediaItemRead[] = []) {
  queryClient.setQueryData(movieKey, {
    items: movies,
  });
  queryClient.setQueryData(showKey, {
    items: shows,
  });
}

describe("REST cache helpers", () => {
  beforeEach(() => {
    queryClient.clear();
    client.setConfig({ baseUrl: location.origin });
  });

  it("removes titles from lists and details, and leaves the others", () => {
    const other = mediaItem({ id: 3, title: "Heat", media_type: "movie" });
    seedLibrary([movie, other], [show]);
    const detailKey = getItemOptions({ path: { item_id: show.id } }).queryKey;
    const seasonsKey = getSeasonsOptions({ path: { item_id: show.id } }).queryKey;
    queryClient.setQueryData(detailKey, show);
    queryClient.setQueryData(seasonsKey, [fixtureSeason()]);

    removeLibraryItems([movie.id, show.id]);

    expect(queryClient.getQueryData(movieKey)).toEqual({ items: [other] });
    expect(queryClient.getQueryData(showKey)).toEqual({ items: [] });
    expect(queryClient.getQueryData(detailKey)).toBeUndefined();
    expect(queryClient.getQueryData(seasonsKey)).toBeUndefined();
  });

  it("applies monitoring to lists and the details the open item follows, without requests", () => {
    seedLibrary([movie], [show]);
    const detailKey = getItemOptions({ path: { item_id: show.id } }).queryKey;
    queryClient.setQueryData(detailKey, show);
    const { calls } = mockFetch({});

    setLibraryItemsMonitored({ item_ids: [show.id], monitored: false });

    expect(findCachedLibraryItem(show.id)?.monitored).toBe(false);
    expect(queryClient.getQueryData(detailKey)).toMatchObject({ monitored: false });
    expect(findCachedLibraryItem(movie.id)).toEqual(movie);
    expect(calls).toHaveLength(0);
  });

  it("upserts items and replaces an entry the list holds", () => {
    seedLibrary([movie], []);

    upsertLibraryItem({ ...movie, title: "Alien: Director Cut" });
    upsertLibraryItem(show);

    expect(queryClient.getQueryData<MediaItemListResponse>(movieKey)).toMatchObject({
      items: [{ id: 1, title: "Alien: Director Cut" }],
    });
    expect(queryClient.getQueryData<MediaItemListResponse>(showKey)).toMatchObject({
      items: [{ id: 2 }],
    });
    expect(findCachedLibraryItem(2)).toEqual(show);
  });

  it("preserves item order in-place when updating existing entries", () => {
    const movie2 = mediaItem({ id: 2, title: "Blade Runner", media_type: "movie" });
    const movie3 = mediaItem({ id: 3, title: "Gladiator", media_type: "movie" });
    seedLibrary([movie, movie2, movie3], []);

    // Update the middle item
    upsertLibraryItem({ ...movie2, title: "Blade Runner 2049" });

    const updated = queryClient.getQueryData<MediaItemListResponse>(movieKey);
    expect(updated?.items.map((item) => item.id)).toEqual([1, 2, 3]);
    expect(updated?.items[1]?.title).toBe("Blade Runner 2049");
  });

  it("moves items between media-type lists", () => {
    seedLibrary([movie], []);

    upsertLibraryItem({ ...movie, media_type: "show" });

    expect(queryClient.getQueryData<MediaItemListResponse>(movieKey)).toMatchObject({
      items: [],
    });
    expect(queryClient.getQueryData<MediaItemListResponse>(showKey)).toMatchObject({
      items: [{ id: 1, media_type: "show" }],
    });
  });

  it("treats an item the server removed as gone", () => {
    seedLibrary([movie], [show]);

    upsertLibraryItem({ ...movie, server_removed_at: "2026-01-01T00:00:00Z" });

    expect(findCachedLibraryItem(movie.id)).toBeUndefined();
  });

  it("marks an item's seasons stale without touching other items", async () => {
    const season = fixtureSeason({
      id: 20,
      media_item_id: show.id,
      season_num: 1,
      title: "Season 1",
    });
    const seasonsKey = getSeasonsOptions({ path: { item_id: show.id } }).queryKey;
    const otherKey = getSeasonsOptions({ path: { item_id: movie.id } }).queryKey;
    queryClient.setQueryData(seasonsKey, [season]);
    queryClient.setQueryData(otherKey, []);

    await invalidateSeasons(show.id);

    expect(queryClient.getQueryState(seasonsKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(otherKey)?.isInvalidated).toBe(false);
  });
});

describe("TMDB matches", () => {
  const tmdbKey = getTmdbItemOptions({ path: { media_type: "movie", tmdb_id: 603 } }).queryKey;
  const libraryKey = listItemsOptions({ query: { media_type: "movie" } }).queryKey;

  beforeEach(() => {
    queryClient.clear();
    queryClient.setQueryData<MediaItemListResponse>(libraryKey, {
      items: [movie],
    });
    queryClient.setQueryData(
      tmdbKey,
      tmdbPreview({ media_type: "movie", tmdb_id: 603, title: "The Matrix", year: 1999 }),
    );
  });

  it("go stale when an item is stored", () => {
    upsertLibraryItem(mediaItem({ ...movie, title: "Alien (edited)" }));
    expect(queryClient.getQueryState(tmdbKey)?.isInvalidated).toBe(false);

    upsertLibraryItem(mediaItem({ id: 7, media_type: "movie", tmdb_id: 603 }));
    expect(queryClient.getQueryState(tmdbKey)?.isInvalidated).toBe(true);
  });

  it("are read again at once by the results on show, but not by an open title", async () => {
    const searchKey = searchTmdbOptions({
      query: { media_type: "movie", query: "matrix" },
    }).queryKey;
    queryClient.setQueryData(searchKey, { results: [], matched: null });
    const reads = vi.fn(async (_key: string) => {});
    const watch = (name: string, queryKey: readonly unknown[]) =>
      new QueryObserver(queryClient, {
        queryKey,
        queryFn: async () => {
          await reads(name);
          return [];
        },
        staleTime: Infinity,
      }).subscribe(() => {});
    onTestFinished(watch("results", searchKey));
    onTestFinished(watch("title", tmdbKey));

    upsertLibraryItem(mediaItem({ id: 7, media_type: "movie", tmdb_id: 603 }));

    await vi.waitFor(() => expect(reads.mock.calls).toEqual([["results"]]));
  });

  it("go stale when an item is removed", () => {
    removeLibraryItems([999]);
    expect(queryClient.getQueryState(tmdbKey)?.isInvalidated).toBe(false);

    removeLibraryItems([movie.id]);
    expect(queryClient.getQueryState(tmdbKey)?.isInvalidated).toBe(true);
  });
});

describe("catalog draft cache", () => {
  it("refreshes catalog member artwork after draft saves and discards without invalidating TMDB artwork", () => {
    queryClient.clear();
    const catalogKey = getTmdbCollectionOptions({
      path: { collection_id: 10 },
      query: { artwork_source: "overturedb" },
    }).queryKey;
    const tmdbKey = getTmdbCollectionOptions({ path: { collection_id: 10 } }).queryKey;
    const detail = catalogDetail();
    for (const draft of [{ ...detail.entry, poster_url: "https://image.test/draft.jpg" }, null]) {
      queryClient.setQueryData(catalogKey, { tmdb_id: 10, title: "Collection", items: [] });
      queryClient.setQueryData(tmdbKey, { tmdb_id: 10, title: "Collection", items: [] });
      storeCatalogDetail(
        { media_type: "movie", entry_key: detail.entry_key },
        { ...detail, draft },
      );
      expect(queryClient.getQueryState(catalogKey)?.isInvalidated).toBe(true);
      expect(queryClient.getQueryState(tmdbKey)?.isInvalidated).toBe(false);
    }
  });

  it("updates every identity alias for the same entry while keeping other media types separate", () => {
    queryClient.clear();
    const oldKey = getCatalogEntryOptions({
      path: { media_type: "show", entry_key: "tvdb-81189" },
    }).queryKey;
    const target = { media_type: "show", entry_key: "tmdb-12" } as const;
    const detail = catalogDetail({
      entry_key: "tmdb-12",
      entry: catalogEntry({ media_type: "show", tmdb_id: 12, tvdb_id: 81_189, seasons: [] }),
    });
    queryClient.setQueryData(oldKey, detail);
    const otherMovieKey = getCatalogEntryOptions({
      path: { media_type: "movie", entry_key: "tmdb-12" },
    }).queryKey;
    const otherMovie = catalogDetail({
      entry_key: "tmdb-12",
      entry: catalogEntry({ tmdb_id: 12 }),
    });
    queryClient.setQueryData(otherMovieKey, otherMovie);
    const updated = {
      ...detail,
      draft: { ...detail.entry, poster_url: "https://image.test/new.jpg" },
    };
    storeCatalogDetail(target, updated);
    expect(queryClient.getQueryData(oldKey)).toEqual(updated);
    expect(queryClient.getQueryData(getCatalogEntryOptions({ path: target }).queryKey)).toEqual(
      updated,
    );
    expect(queryClient.getQueryData(otherMovieKey)).toEqual(otherMovie);
  });
});

describe("what the server says changed", () => {
  const itemKey = getItemOptions({ path: { item_id: 1 } }).queryKey;
  const collectionsKey = listCollectionsOptions().queryKey;
  const invalidated = (key: readonly unknown[]) => queryClient.getQueryState(key)?.isInvalidated;

  beforeEach(() => {
    queryClient.clear();
    queryClient.setQueryData(movieKey, { items: [] });
    queryClient.setQueryData(itemKey, movie);
    queryClient.setQueryData(collectionsKey, []);
    queryClient.setQueryData(["a key of no operation"], 1);
  });

  it("re-reads the titles' details, not their lists, when collections hold others", async () => {
    await invalidateCollectionLinks();

    expect(invalidated(itemKey)).toBe(true);
    expect(invalidated(movieKey)).toBe(false);
    expect(invalidated(collectionsKey)).toBe(false);
  });

  it("re-reads everything realtime patches after a reconnect", async () => {
    await invalidateReconnectData();

    for (const key of [itemKey, movieKey, collectionsKey]) expect(invalidated(key)).toBe(true);
    expect(invalidated(["a key of no operation"])).toBe(false);
  });

  it("patches lists that are still loading once they arrive, not before", () => {
    queryClient.clear();
    const entriesKey = listCatalogEntriesOptions({ query: { media_type: "movie" } }).queryKey;
    const cache = queryClient.getQueryCache();
    for (const queryKey of [movieKey, entriesKey, itemKey]) cache.build(queryClient, { queryKey });

    removeLibraryItems([5]);
    setLibraryItemsMonitored({ item_ids: [1], monitored: true });
    storeCatalogDetail({ media_type: "movie", entry_key: "tmdb-348" }, catalogDetail());

    expect(queryClient.getQueryData(movieKey)).toBeUndefined();
    expect(queryClient.getQueryData(entriesKey)).toBeUndefined();
    expect(queryClient.getQueryData(itemKey)).toBeUndefined();
  });
});
