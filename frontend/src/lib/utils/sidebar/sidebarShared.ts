import type {
  AssetStatus,
  CatalogEntryRow,
  CollectionGroupRead,
  CollectionRead,
  MediaItemSummary,
  MediaType,
  ServerAsset,
} from "../../../generated/rest/types.gen";
import type { SELECTED_ART_SOURCE_LABELS } from "../../../generated/settings";
import { UNMANAGED_GROUP } from "../../../generated/settings";

/** Inclusive bounds; null leaves that side open, and two nulls disable the filter. */
export type NumberRange = {
  min: number | null;
  max: number | null;
};

export type SidebarTab = MediaType;
export type SidebarMode = "items" | "collections";
/** How the library's collections are listed: inside their groups, or all at once. */
export type CollectionListing = "groups" | "collections";
export type SidebarSource = "library" | "overturedb";
export type SidebarSortDir = "asc" | "desc";
export type StatusTone = "success" | "warning" | "danger" | "downloading";

/** The hosts a selected artwork is attributed to. */
export type SelectedArtSource = keyof typeof SELECTED_ART_SOURCE_LABELS;

/** Which list a search applies to. */
export type ListScope = "library" | "collections" | "overturedb";
/** Which list a filter applies to: TMDB's results have their own. */
export type FilterScope = ListScope | "tmdb";
/** Which list a sort applies to; each remembers its own, and groups sort as groups. */
export type SortScope = FilterScope | "groups";

/** A TMDB search result as its sorts and filters see it, with its place in TMDB's order. */
export type TmdbRow = {
  title: string;
  year: number | null;
  rank: number;
  in_library: boolean;
  in_overturedb: boolean;
};

/** A collection group as the sidebar lists it, with what its collections add up to. */
export type CollectionGroupRow = {
  title: string;
  collections: number;
  items: number;
  /** When a collection in it was last added or synced, or null. */
  added: number | null;
  synced: number | null;
};

/** What each list's rows are. */
export type ScopeRows = {
  library: MediaItemSummary;
  collections: CollectionRead;
  overturedb: CatalogEntryRow;
  groups: CollectionGroupRow;
  tmdb: TmdbRow;
};

export type Predicate<T> = (entry: T) => boolean;
export type Row = MediaItemSummary | CollectionRead;

export const titleCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

export function timestamp(value: string | null): number | null {
  return value ? Date.parse(value) : null;
}

/** The list a sidebar source and mode show. */
export function sortScope(source: SidebarSource, mode: SidebarMode): ListScope {
  if (source === "overturedb") return "overturedb";
  return mode === "collections" ? "collections" : "library";
}

/** Catalog badges describe what the entry settles: a link it holds, or that there is no theme. */
export function catalogStatus(entry: {
  media_type: CatalogEntryRow["media_type"];
  poster_url: string | null;
  background_url: string | null;
  youtube_id_overturedb: string | null;
  youtube_id_themerrdb: string | null;
  no_theme?: boolean | null;
  seasons?: { season_num: number; poster_url: string | null }[] | null;
  season_posters?: number;
}): Record<ServerAsset | "art", StatusTone> {
  const poster = !!entry.poster_url;
  const background = !!entry.background_url;
  const seasons = entry.seasons?.some((season) => !!season.poster_url) ?? !!entry.season_posters;
  const artwork = [poster, background, ...(entry.media_type === "show" ? [seasons] : [])];
  return {
    poster: poster ? "success" : "danger",
    background: background ? "success" : "danger",
    season_poster: seasons ? "success" : "danger",
    art: artwork.every(Boolean) ? "success" : artwork.some(Boolean) ? "warning" : "danger",
    theme:
      entry.youtube_id_overturedb || entry.youtube_id_themerrdb || entry.no_theme
        ? "success"
        : "danger",
  };
}

export function isRangeActive(range: NumberRange): boolean {
  return range.min !== null || range.max !== null;
}

/** Whether a known value lies within the inclusive range; unknown values never do. */
export function inRange(value: number | null, range: NumberRange): boolean {
  return (
    value !== null &&
    (range.min === null || value >= range.min) &&
    (range.max === null || value <= range.max)
  );
}

const STATUS_TONES: Record<AssetStatus, StatusTone> = {
  complete: "success",
  partial: "warning",
  missing: "danger",
};

/** The tone of an asset status the backend reported, on the sidebar and the detail page. */
export function statusTone(status: AssetStatus, downloading: boolean): StatusTone {
  return downloading ? "downloading" : STATUS_TONES[status];
}

/** Rows mounted beyond each edge of the sidebar's viewport, so they load before they show. */
export const SIDEBAR_OVERSCAN_ROWS = 20;

/** Screens of rows below and above the viewport whose posters are fetched ahead. */
const PRELOAD_SCREENS = 2;

/**
 * The rows whose posters to fetch ahead once scrolling settles, given the
 * rows on screen (`first` up to `end`): up to a screen past the mounted
 * rows, below first (the usual way on), each side nearest first.
 */
export function rowsToPreload<T>(rows: readonly T[], first: number, end: number): T[] {
  const count = rows.length;
  const span = Math.max(1, end - first) * PRELOAD_SCREENS;
  const belowStart = Math.min(count, end + SIDEBAR_OVERSCAN_ROWS);
  const belowEnd = Math.min(count, belowStart + span);
  const aboveEnd = Math.min(count, Math.max(0, first - SIDEBAR_OVERSCAN_ROWS));
  const aboveStart = Math.max(0, aboveEnd - span);
  return [...rows.slice(belowStart, belowEnd), ...rows.slice(aboveStart, aboveEnd).toReversed()];
}

/**
 * Whether a collection is listed under *group*. Every collection Overture
 * manages is in a group, and the virtual Unmanaged one holds every collection
 * without a rule, so those appear nowhere else.
 */
export function inCollectionGroup(
  collection: Pick<CollectionRead, "collection_group" | "managed">,
  group: string,
): boolean {
  return collection.managed ? collection.collection_group === group : group === UNMANAGED_GROUP;
}

/**
 * Every group, empty or not, and any a collection names that the group list
 * has yet to load, as after saving into a new one; then Unmanaged while it
 * holds one of `collections`.
 */
export function sidebarGroupNames(
  saved: readonly CollectionGroupRead[],
  collections: readonly CollectionRead[],
): string[] {
  const names = new Set(saved.map((group) => group.name));
  for (const row of collections) {
    if (row.managed && row.collection_group) names.add(row.collection_group);
  }
  return collections.some((row) => !row.managed) ? [...names, UNMANAGED_GROUP] : [...names];
}
