import type {
  ArtAssetSummary,
  MediaItemRead,
  MediaItemSummary,
} from "../../generated/rest/types.gen";

/* Kept free of the query client so Node-side code, such as the end-to-end fixtures, can import it. */

function toArtSummary(asset: MediaItemRead["assets"]["poster"]): ArtAssetSummary {
  return {
    status: asset.status,
    source: asset.source,
    width: asset.width,
    height: asset.height,
    file_hash: asset.file?.hash ?? null,
    url: asset.url,
    preview_url: asset.preview_url,
  };
}

export function toLibrarySummary(item: MediaItemRead): MediaItemSummary {
  const { poster, background, theme } = item.assets;
  return {
    id: item.id,
    media_type: item.media_type,
    title: item.title,
    sort_title: item.sort_title,
    year: item.year,
    tmdb_id: item.tmdb_id,
    tvdb_id: item.tvdb_id,
    imdb_id: item.imdb_id,
    has_folder: item.has_folder,
    library_ids: item.library_ids,
    monitored: item.monitored,
    directors: item.directors,
    studio: item.studio,
    assets: {
      poster: toArtSummary(poster),
      background: toArtSummary(background),
      theme: {
        status: theme.status,
        youtube_id: theme.youtube_id,
        youtube_id_source: theme.youtube_id_source,
        youtube_title: theme.youtube_title,
        duration: theme.duration,
      },
    },
    art_status: item.art_status,
    season_posters_status: item.season_posters_status,
    server_poster_version: item.server_poster_version,
    server_background_version: item.server_background_version,
    season_posters_sources: item.season_posters_sources,
    season_posters_width: item.season_posters_width,
    has_incorrect_aspect_ratio: item.has_incorrect_aspect_ratio,
    catalog_complete: item.catalog_complete,
    catalog_themerrdb: item.catalog_themerrdb,
    metadata_issues: item.metadata_issues,
    catalog_selections: item.catalog_selections,
    last_synced_at: item.last_synced_at,
    last_matched_at: item.last_matched_at,
    server_added_at: item.server_added_at,
  };
}
