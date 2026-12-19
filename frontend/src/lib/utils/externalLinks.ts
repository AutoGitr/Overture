import type { ArtType, CatalogMediaType, MediaItemRead } from "../../generated/rest/types.gen";
import type { AssetMode } from "./artTypes";

/** What the detail view shows: a stored item, or a TMDB title not yet stored. */
export type DetailSubject = Pick<
  MediaItemRead,
  "title" | "year" | "tmdb_id" | "tvdb_id" | "imdb_id"
> & { media_type: CatalogMediaType };

export function buildTmdbUrl(
  item: DetailSubject | null,
  mode: AssetMode,
  artType: ArtType,
  season: { season_num: number } | null,
) {
  if (!item?.tmdb_id) return null;
  const base =
    item.media_type === "collection"
      ? `https://www.themoviedb.org/collection/${item.tmdb_id}`
      : `https://www.themoviedb.org/${item.media_type === "movie" ? "movie" : "tv"}/${item.tmdb_id}`;
  if (mode !== "art") return base;
  if (artType === "poster") return `${base}/images/posters`;
  if (artType === "background") return `${base}/images/backdrops`;
  if (item.media_type === "show" && season) {
    return `${base}/season/${season.season_num}/images/posters`;
  }
  return base;
}

/** TVDB's slugs cannot be derived from a title, so its ID redirect finds the page. */
export function buildTvdbUrl(item: DetailSubject | null) {
  if (!item?.tvdb_id || item.media_type === "collection") return null;
  return `https://thetvdb.com/dereferrer/${item.media_type === "movie" ? "movie" : "series"}/${item.tvdb_id}`;
}

/** What TPDb and Mediux both call the titles of each type. */
const SECTIONS: Record<CatalogMediaType, string> = {
  movie: "movies",
  show: "shows",
  collection: "collections",
};

export function buildPosterDbUrl(item: DetailSubject | null) {
  if (!item?.title) return null;
  const term = encodeURIComponent(item.title).replaceAll("%20", "+");
  return `https://theposterdb.com/search?term=${term}&section=${SECTIONS[item.media_type]}`;
}

/** Mediux numbers its titles as TMDB does. */
export function buildMediuxUrl(item: DetailSubject | null) {
  return item?.tmdb_id ? `https://mediux.io/${SECTIONS[item.media_type]}/${item.tmdb_id}` : null;
}

export function buildMediuxSetUrl(setId: number) {
  return `https://mediux.io/sets/${setId}`;
}

export function buildImdbUrl(imdbId: string) {
  return `https://www.imdb.com/title/${encodeURIComponent(imdbId)}/`;
}
