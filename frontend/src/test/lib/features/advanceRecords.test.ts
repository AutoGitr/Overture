import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  listCollectionsOptions,
  listItemsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import {
  catalogPageRecord,
  catalogRowRecord,
  collectionPageRecord,
  collectionRecord,
  itemPageRecord,
  itemRecord,
  tmdbRecord,
} from "../../../lib/features/advanceRecords";
import type { CatalogContext } from "../../../lib/features/catalogDraft";
import { upsertLibraryItem } from "../../../lib/rest/cache";
import { queryClient } from "../../../lib/rest/queryClient";
import { route } from "../../../lib/router/routes";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import type { AdvanceRecord } from "../../../lib/stores/sidebarState.svelte";
import {
  appSettings,
  assetFile,
  catalogDetail,
  catalogEntry,
  catalogRow,
  collection,
  mediaItem,
  season,
} from "../../helpers/fixtures";
import { mockFetchRoutes, mockOutage } from "../../helpers/fetch";

const { preloadImages, prefetchItemPage } = vi.hoisted(() => ({
  preloadImages: vi.fn(),
  prefetchItemPage: vi.fn(),
}));
vi.mock("../../../lib/utils/sidebar/imagePreload", () => ({ preloadImages }));
vi.mock("../../../lib/features/itemPrefetch", () => ({ prefetchItemPage }));

const complete = { status: "complete" } as const;

/** Its slots in order, with a mark after the complete ones. */
function slotsOf(record: AdvanceRecord | null) {
  return record?.slots.map(({ slot, complete: done }) => (done ? `${slot} ✓` : slot));
}

/** Where each of its slots, and *more*, opens. */
async function addresses(record: AdvanceRecord, ...more: Parameters<AdvanceRecord["open"]>[0][]) {
  const opened: string[] = [];
  for (const slot of [...record.slots.map((each) => each.slot), ...more]) {
    const left = route.pathname;
    record.open(slot);
    await vi.waitFor(() => expect(route.pathname).not.toBe(left));
    opened.push(route.pathname);
  }
  return opened;
}

beforeEach(() => {
  queryClient.clear();
  settingsState.load(appSettings());
  settingsState.show_background_image = true;
});

afterEach(() => settingsState.reset());

describe("a library title", () => {
  it("has its art and theme, and a show's seasons as one slot", async () => {
    const movie = mediaItem({ id: 1, title: "Alien", assets: { background: complete } });
    expect(slotsOf(itemRecord(movie))).toEqual(["poster", "background ✓", "theme"]);
    expect(await addresses(itemRecord(movie))).toEqual([
      "/movies/1-alien/art/poster",
      "/movies/1-alien/art/background",
      "/movies/1-alien/themes",
    ]);
    const show = mediaItem({ media_type: "show", season_posters_status: "complete" });
    expect(slotsOf(itemRecord(show))).toEqual(["poster", "background", "seasons ✓", "theme"]);
  });

  it("follows the library as a save completes a slot", () => {
    const item = mediaItem({ id: 1 });
    queryClient.setQueryData(listItemsOptions().queryKey, { items: [item] });
    const record = itemRecord(item);
    upsertLibraryItem(mediaItem({ id: 1, assets: { poster: complete } }));
    expect(slotsOf(record)).toEqual(["poster ✓", "background", "theme"]);
  });

  it("has each season on its page, in order", async () => {
    mockFetchRoutes({
      "/api/library/items/7/seasons": [
        season({ id: 2, season_num: 2, poster: complete }),
        season({ id: 5, season_num: 0 }),
      ],
    });
    const page = await itemPageRecord(mediaItem({ id: 7, media_type: "show" }));
    expect(slotsOf(page)).toEqual(["poster", "background", "season:0", "season:2 ✓", "theme"]);
    expect(slotsOf(await itemPageRecord(mediaItem({ id: 1 })))).toEqual([
      "poster",
      "background",
      "theme",
    ]);
  });

  it("is not a show without seasons when they cannot be read", async () => {
    mockOutage({ "/api/library/items/7/seasons": [] });
    expect(await itemPageRecord(mediaItem({ id: 7, media_type: "show" }))).toBeNull();
  });

  it("prepares its page and images", () => {
    itemRecord(
      mediaItem({
        id: 3,
        folder_path: "/movies/Next",
        assets: { poster: { file: assetFile("p3") }, background: { file: assetFile("b3") } },
      }),
    ).preload?.("background");
    expect(prefetchItemPage).toHaveBeenCalledExactlyOnceWith(3, "background");
    expect(preloadImages).toHaveBeenCalledExactlyOnceWith(
      [
        "/api/library/items/3/local-image/poster?t=p3&size=display",
        "/api/library/items/3/local-image/background?t=b3&size=display",
      ],
      "next",
    );
  });
});

it("opens a TMDB title at its poster or theme", async () => {
  const title = { media_type: "movie", tmdb_id: 603, title: "The Matrix" };
  expect(await addresses(tmdbRecord(title as Parameters<typeof tmdbRecord>[0]))).toEqual([
    "/movies/tmdb-603-the-matrix/art/poster",
    "/movies/tmdb-603-the-matrix/themes",
  ]);
});

describe("a library collection", () => {
  it("has a theme only where a server keeps collection themes", async () => {
    const saga = collection({ id: 4, title: "Saga", assets: { poster: complete } });
    expect(slotsOf(collectionRecord(saga))).toEqual(["poster ✓", "background", "theme"]);
    expect(await addresses(collectionRecord(saga))).toEqual([
      "/collections/4-saga/art/poster",
      "/collections/4-saga/art/background",
      "/collections/4-saga/themes",
    ]);
    settingsState.load(appSettings({ collection_themes_unavailable: "No folder" }));
    expect(slotsOf(collectionRecord(saga))).toEqual(["poster ✓", "background"]);
  });

  it("is the loaded one on its page", () => {
    expect(collectionPageRecord(4)).toBeNull();
    const row = collection({ id: 4 });
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 4, assets: { theme: complete } }),
    ]);
    expect(slotsOf(collectionPageRecord(4))).toEqual(["poster", "background", "theme ✓"]);
    expect(slotsOf(collectionRecord(row))).toEqual(["poster", "background", "theme ✓"]);
  });

  it("prepares its images", () => {
    collectionRecord(
      collection({ id: 3, server_poster_version: "p3", server_background_version: "b3" }),
    ).preload?.("poster");
    expect(preloadImages).toHaveBeenCalledExactlyOnceWith(
      [
        "/api/collections/3/image/poster?t=p3&size=display",
        "/api/collections/3/image/background?t=b3&size=display",
      ],
      "next",
    );
  });
});

describe("a catalog entry", () => {
  it("has its art, seasons and theme", async () => {
    const show = catalogRow({ media_type: "show", entry_key: "tmdb-5", season_posters: 2 });
    expect(slotsOf(catalogRowRecord(show))).toEqual(["poster", "background", "seasons ✓", "theme"]);
    expect(await addresses(catalogRowRecord(show), "season:3")).toEqual([
      "/overturedb/shows/tmdb-5/art/poster",
      "/overturedb/shows/tmdb-5/art/background",
      "/overturedb/shows/tmdb-5/art/seasons",
      "/overturedb/shows/tmdb-5/themes",
      "/overturedb/shows/tmdb-5/art/seasons/3",
    ]);
    expect(slotsOf(catalogRowRecord(catalogRow()))).not.toContain("seasons");
  });

  it("counts on its page the poster of the style shown and each season's", () => {
    const poster_url = "https://image.tmdb.org/t/p/original/a.jpg";
    const context = (
      entry: ReturnType<typeof catalogEntry>,
      shown: Partial<CatalogContext>,
    ): CatalogContext => ({
      detail: catalogDetail({ entry }),
      entry,
      posterField: "poster_url",
      target: { media_type: "show", entry_key: "tmdb-1" },
      draft: {} as unknown as CatalogContext["draft"],
      seasons: [],
      ...shown,
    });
    const show = catalogEntry({
      media_type: "show",
      seasons: [{ season_num: 1, poster_url }],
    });
    const preview = { title: null, poster_url: null, poster_preview_url: null };
    const seasons = [1, 2].map((season_num) => ({ ...preview, season_num }));
    expect(slotsOf(catalogPageRecord(context(show, { seasons })))).toEqual([
      "poster",
      "background",
      "season:1 ✓",
      "season:2",
      "theme",
    ]);
    expect(
      slotsOf(
        catalogPageRecord(
          context(catalogEntry({ media_type: "collection", poster_url_matte: poster_url }), {
            posterField: "poster_url_matte",
            target: { media_type: "collection", entry_key: "tmdb-1" },
          }),
        ),
      ),
    ).toEqual(["poster ✓", "background", "theme"]);
  });
});
