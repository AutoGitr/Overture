import { getSeasonsOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CatalogEntryRow,
  CollectionRead,
  MediaItemRead,
  MediaItemSummary,
  TmdbItemResult,
} from "../../generated/rest/types.gen";
import { collectionDetailImageUrls, itemDetailImageUrls } from "../rest/artDisplay";
import { findCachedCollection, findCachedLibraryItem, type CatalogTarget } from "../rest/cache";
import { queryClient } from "../rest/queryClient";
import { goToCatalogEntry, goToCollection, goToItem } from "../router/routes";
import { settingsState } from "../stores/settingsState.svelte";
import type { AdvanceRecord } from "../stores/sidebarState.svelte";
import type { Slot } from "../utils/artTypes";
import { preloadImages } from "../utils/sidebar/imagePreload";
import { catalogStatus } from "../utils/sidebar/sidebarShared";
import type { CatalogContext } from "./catalogDraft";
import { prefetchItemPage } from "./itemPrefetch";

type SlotState = AdvanceRecord["slots"][number];

export const itemKey = (id: number) => `item:${id}`;
export const tmdbKey = (mediaType: string, tmdbId: number) => `tmdb:${mediaType}:${tmdbId}`;
export const collectionKey = (id: number) => `collection:${id}`;
export const catalogKey = (target: { media_type: string; entry_key: string }) =>
  `catalog:${target.media_type}:${target.entry_key}`;

/** The state of *slot*, whose asset has *status*. */
function held(slot: Slot, status: string | null): SlotState {
  return { slot, complete: status === "complete" };
}

function itemSlots(item: MediaItemSummary, seasons: SlotState[]): SlotState[] {
  return [
    held("poster", item.assets.poster.status),
    held("background", item.assets.background.status),
    ...seasons,
    held("theme", item.assets.theme.status),
  ];
}

/**
 * A library title; its seasons are one slot until its page lists them. The
 * slots follow the library as saves and live updates change it.
 */
export function itemRecord(row: MediaItemSummary): AdvanceRecord {
  const current = () => findCachedLibraryItem(row.id) ?? row;
  return {
    key: itemKey(row.id),
    get slots() {
      const item = current();
      return itemSlots(
        item,
        item.media_type === "show" ? [held("seasons", item.season_posters_status)] : [],
      );
    },
    open: (slot) => void goToItem(row, slot),
    preload(slot) {
      prefetchItemPage(row.id, slot);
      preloadImages(itemDetailImageUrls(current(), settingsState.show_background_image), "next");
    },
  };
}

/**
 * The open library title with each season of a show, or null when they cannot
 * be read: seasons still unknown are not a show without any.
 */
export async function itemPageRecord(item: MediaItemRead): Promise<AdvanceRecord | null> {
  if (item.media_type !== "show") return { ...itemRecord(item), slots: itemSlots(item, []) };
  const seasons = await queryClient
    .query(getSeasonsOptions({ path: { item_id: item.id } }))
    .catch(() => null);
  return (
    seasons && {
      ...itemRecord(item),
      slots: itemSlots(
        item,
        seasons
          .toSorted((a, b) => a.season_num - b.season_num)
          .map(({ season_num, poster }) => held(`season:${season_num}`, poster.status)),
      ),
    }
  );
}

/** A TMDB title not yet stored, which has nothing chosen. */
export function tmdbRecord(title: TmdbItemResult): AdvanceRecord {
  return {
    key: tmdbKey(title.media_type, title.tmdb_id),
    slots: [held("poster", null), held("theme", null)],
    open: (slot) => void goToItem(title, slot),
  };
}

/** A library collection; it has no theme where no server keeps collection themes. */
export function collectionRecord(row: CollectionRead): AdvanceRecord {
  const current = () => findCachedCollection(row.id) ?? row;
  return {
    key: collectionKey(row.id),
    get slots() {
      const { poster, background, theme } = current().assets;
      return [
        held("poster", poster.status),
        held("background", background.status),
        ...(settingsState.current.collection_themes_unavailable === null
          ? [held("theme", theme.status)]
          : []),
      ];
    },
    open: (slot) => goToCollection(row, slot),
    preload: () =>
      preloadImages(
        collectionDetailImageUrls(current(), settingsState.show_background_image),
        "next",
      ),
  };
}

/** The open collection, which the sidebar may list under other filters. */
export function collectionPageRecord(id: number): AdvanceRecord | null {
  const row = findCachedCollection(id);
  return row ? collectionRecord(row) : null;
}

function catalogRecord(
  target: CatalogTarget,
  entry: Parameters<typeof catalogStatus>[0],
  seasons: SlotState[],
): AdvanceRecord {
  const status = catalogStatus(entry);
  return {
    key: catalogKey(target),
    slots: [
      { slot: "poster", complete: status.poster === "success" },
      { slot: "background", complete: status.background === "success" },
      ...seasons,
      { slot: "theme", complete: status.theme === "success" },
    ],
    open: (slot) => goToCatalogEntry(target, slot),
  };
}

/** A catalog row; its seasons are one slot until its page lists them. */
export function catalogRowRecord(row: CatalogEntryRow): AdvanceRecord {
  return catalogRecord(
    row,
    row,
    row.media_type === "show" ? [{ slot: "seasons", complete: row.season_posters > 0 }] : [],
  );
}

/** The open catalog entry, its draft included, with each season of a show. */
export function catalogPageRecord(catalog: CatalogContext): AdvanceRecord {
  const posters = new Set(catalog.entry.seasons?.map((season) => season.season_num));
  return catalogRecord(
    catalog.target,
    {
      ...catalog.entry,
      poster_url: catalog.entry[catalog.posterField],
      media_type: catalog.target.media_type,
    },
    catalog.seasons.map(({ season_num }) => ({
      slot: `season:${season_num}` as const,
      complete: posters.has(season_num),
    })),
  );
}
