import type { CatalogMediaType, MediaItemRead } from "../../generated/rest/types.gen";
import { slotSeason, type Slot } from "./artTypes";

/** What other sites are linked by: a title's or collection's name and IDs. */
export type LinkedRecord = Pick<
  MediaItemRead,
  "title" | "year" | "tmdb_id" | "tvdb_id" | "imdb_id"
> & { media_type: CatalogMediaType };

/** The subject's page on TMDB, at the images of the art *slot* shows. */
export function buildTmdbUrl(item: LinkedRecord | null, slot: Slot) {
  if (!item?.tmdb_id) return null;
  const base =
    item.media_type === "collection"
      ? `https://www.themoviedb.org/collection/${item.tmdb_id}`
      : `https://www.themoviedb.org/${item.media_type === "movie" ? "movie" : "tv"}/${item.tmdb_id}`;
  if (slot === "poster") return `${base}/images/posters`;
  if (slot === "background") return `${base}/images/backdrops`;
  const season = slotSeason(slot);
  return item.media_type === "show" && season !== null
    ? `${base}/season/${season}/images/posters`
    : base;
}

/** TVDB's slugs cannot be derived from a title, so its ID redirect finds the page. */
export function buildTvdbUrl(item: LinkedRecord | null) {
  if (!item?.tvdb_id || item.media_type === "collection") return null;
  return `https://thetvdb.com/dereferrer/${item.media_type === "movie" ? "movie" : "series"}/${item.tvdb_id}`;
}

/** What TPDb and Mediux both call the titles of each type. */
const SECTIONS: Record<CatalogMediaType, string> = {
  movie: "movies",
  show: "shows",
  collection: "collections",
};

export function buildPosterDbUrl(item: LinkedRecord | null) {
  if (!item?.title) return null;
  const term = encodeURIComponent(item.title).replaceAll("%20", "+");
  return `https://theposterdb.com/search?term=${term}&section=${SECTIONS[item.media_type]}`;
}

/** Mediux numbers its titles as TMDB does. */
export function buildMediuxUrl(item: LinkedRecord | null) {
  return item?.tmdb_id ? `https://mediux.io/${SECTIONS[item.media_type]}/${item.tmdb_id}` : null;
}

export function buildMediuxSetUrl(setId: number) {
  return `https://mediux.io/sets/${setId}`;
}

export function buildImdbUrl(imdbId: string) {
  return `https://www.imdb.com/title/${encodeURIComponent(imdbId)}/`;
}
