import type {
  ArtCandidate,
  AssetRead,
  CollectionRead,
  MediaItemRead,
  MediaItemSummary,
  ProxyCollectionImageData,
  SeasonRead,
} from "../../generated/rest/types.gen";
import {
  collectionProviderArtUrl,
  itemProviderArtUrl,
  localCollectionImageUrl,
  localItemImageUrl,
  localSeasonImageUrl,
  seasonProviderArtUrl,
} from "../rest/urls";
import { SELECTED_ART_SOURCE_LABELS } from "../../generated/settings";

/** Either the slim library list summary or a full item detail record. */
export type MediaItemLike = MediaItemSummary | MediaItemRead;

/** The rendition sized for the detail page; no size means the original image. */
type ImageSize = NonNullable<NonNullable<ProxyCollectionImageData["query"]>["size"]>;

/**
 * How a remote poster (TMDB, fanart.tv, TheTVDB) is shown: by its preview,
 * the size of an art grid card and of the detail poster, when its source has
 * one. A search result and its detail page share it.
 */
export function remotePosterUrl(art: {
  poster_url?: string | null;
  poster_preview_url?: string | null;
}): string | null {
  return art.poster_preview_url ?? art.poster_url ?? null;
}

/** How a stored remote selection is shown: by its preview when its source has one. */
function assetPreviewUrl(asset: AssetRead): string | null {
  return asset.preview_url ?? asset.url;
}

/**
 * The library's local file of a catalog entry's art, when the title or
 * collection the entry describes has it selected; the link is fetched otherwise.
 */
export function catalogLocalArtUrl(
  entry: {
    local_art: Record<string, string>;
    library_item_id: number | null;
    library_collection_id: number | null;
  },
  url: string | null | undefined,
  artType: "poster" | "background",
): string | null {
  const hash = url ? entry.local_art[url] : undefined;
  if (!hash) return null;
  if (entry.library_item_id !== null)
    return localItemImageUrl(
      { item_id: entry.library_item_id, art_type: artType },
      { t: hash, size: "display" },
    );
  if (entry.library_collection_id !== null)
    return localCollectionImageUrl(
      { collection_id: entry.library_collection_id, art_type: artType },
      { t: hash, size: "display" },
    );
  return null;
}

function hasItemFolder(item: MediaItemLike): boolean {
  return "has_folder" in item ? item.has_folder : Boolean(item.folder_path);
}

/**
 * An item's art: its local file first, then the image the lead media server
 * shows, when it shows one. Without a size it is the original image.
 */
function itemArtUrl(
  item: MediaItemLike | null,
  artType: "poster" | "background",
  size?: ImageSize,
): string | null {
  if (!item) return null;
  const asset = item.assets[artType];
  const hash = "file_hash" in asset ? asset.file_hash : asset.file?.hash;
  if (hash) {
    return localItemImageUrl({ item_id: item.id, art_type: artType }, { t: hash, size });
  }
  const serverVersion =
    artType === "poster" ? item.server_poster_version : item.server_background_version;
  if (serverVersion) {
    return itemProviderArtUrl({ item_id: item.id }, { type: artType, t: serverVersion, size });
  }
  // Remote links are never shown in place of a file, except for an item
  // without a folder (chosen from TMDB), which can only ever show its choice.
  if (hasItemFolder(item)) return null;
  if (artType === "background") return asset.url;
  return size ? (asset.preview_url ?? asset.url) : asset.url;
}

/**
 * The one URL an item's art is shown by, in the sidebar, on the detail page
 * and when fetched ahead, so an image loaded once shows everywhere at once.
 * Local and media server art use their display thumbnail; a remote poster
 * uses its preview.
 */
export function itemArtDisplayUrl(
  item: MediaItemLike | null,
  artType: "poster" | "background",
): string | null {
  return itemArtUrl(item, artType, "display");
}

/** The original poster, for opening in a new tab. */
export function itemPosterOriginalUrl(item: MediaItemLike | null): string | null {
  return itemArtUrl(item, "poster");
}

export function seasonPosterUrls(
  item: MediaItemLike | null,
  season: SeasonRead,
): { src: string | null; fallbackSrc: string | null } {
  if (!item) return { src: null, fallbackSrc: null };

  const fileHash = season.poster.file?.hash;
  const localUrl = fileHash
    ? localSeasonImageUrl({ season_id: season.id }, { t: fileHash, size: "display" })
    : null;
  const serverUrl = season.server_poster_version
    ? seasonProviderArtUrl(
        { season_id: season.id },
        { t: season.server_poster_version, size: "display" },
      )
    : null;

  if (localUrl) return { src: localUrl, fallbackSrc: serverUrl };
  // As for items, only a season of an item without a folder shows its remote choice.
  const chosenUrl = hasItemFolder(item) ? null : assetPreviewUrl(season.poster);
  return { src: serverUrl ?? chosenUrl, fallbackSrc: null };
}

/** How an art candidate is shown in the art grid. */
export function candidateImageUrl(art: ArtCandidate): string {
  return art.preview_url || art.url;
}

/** The detail page's poster and, when it is shown, background for an item. */
export function itemDetailImageUrls(item: MediaItemLike, withBackground: boolean): string[] {
  return [
    itemArtDisplayUrl(item, "poster"),
    withBackground ? itemArtDisplayUrl(item, "background") : null,
  ].filter((url): url is string => url !== null);
}

/**
 * A collection's art, like an item's: the image Overture uploaded, from its
 * cache, then the media server's copy, named by its version. Without a size
 * it is the original image.
 */
function collectionArtUrl(
  collection: CollectionRead | null,
  artType: "poster" | "background",
  size?: ImageSize,
): string | null {
  if (!collection) return null;
  const hash = collection.assets[artType].content_hash;
  if (hash) {
    return localCollectionImageUrl(
      { collection_id: collection.id, art_type: artType },
      { t: hash, size },
    );
  }
  const version =
    artType === "poster" ? collection.server_poster_version : collection.server_background_version;
  return version
    ? collectionProviderArtUrl(
        { collection_id: collection.id, art_type: artType },
        { t: version, size },
      )
    : null;
}

/** The one URL a collection's art is shown by, in the sidebar and on the detail page. */
export function collectionArtDisplayUrl(
  collection: CollectionRead | null,
  artType: "poster" | "background",
): string | null {
  return collectionArtUrl(collection, artType, "display");
}

/** The detail page's poster and, when it is shown, background for a collection. */
export function collectionDetailImageUrls(
  collection: CollectionRead,
  withBackground: boolean,
): string[] {
  return [
    collectionArtDisplayUrl(collection, "poster"),
    withBackground ? collectionArtDisplayUrl(collection, "background") : null,
  ].filter((url): url is string => url !== null);
}

/** The original poster, for opening in a new tab. */
export function collectionPosterOriginalUrl(collection: CollectionRead | null): string | null {
  return collectionArtUrl(collection, "poster");
}

/** Where a candidate comes from, by its source's name when it is a known one. */
export function candidateSourceLabel(art: ArtCandidate): string | null {
  if (!art.source) return null;
  return art.source in SELECTED_ART_SOURCE_LABELS
    ? SELECTED_ART_SOURCE_LABELS[art.source as keyof typeof SELECTED_ART_SOURCE_LABELS]
    : art.source;
}
