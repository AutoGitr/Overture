import packageJson from "../../../package.json" with { type: "json" };
import {
  DEFAULT_APP_SETTINGS,
  DEFAULT_COLLECTION_RULE,
  DEFAULT_GENERATOR,
  DEFAULT_GROUP_POLICY,
} from "../../generated/settings";
import type { LiveEvent } from "../../lib/realtime/events";
import type { DetailSubject } from "../../lib/features/detailSubject";
import type { JobLogFeed } from "../../lib/stores/jobLogFeed.svelte";
import type { CriteriaTarget } from "../../lib/utils/collections/collectionCriteria";
import type { FilterContext } from "../../lib/utils/sidebar/sidebarFilters";
import type { FilterScope, TmdbRow } from "../../lib/utils/sidebar/sidebarShared";
import type {
  AddedCollection,
  AppSettingsRead,
  ArtCandidate,
  ArtMatchResponse,
  AssetFileRead,
  AssetIssue,
  AssetRead,
  AssetsScheduleRead,
  AuditResult,
  CatalogEntry,
  CatalogEntryDetail,
  CatalogEntryRow,
  CatalogStatus,
  CollectionCapabilities,
  CollectionDetail,
  CollectionDimensionRead,
  CollectionGeneratorOutput,
  CollectionRead,
  CollectionRuleRead,
  DownloadEvent,
  DownloadStatus,
  FilterGroupOutput,
  JobEvent,
  JobKind,
  JobLogEntry,
  JobOutcome,
  LifecycleStatus,
  MediaItemRead,
  MediaItemSummary,
  MediaServerRead,
  PortableCollectionOutput,
  PortableGroupOutput,
  PresetListing,
  RealtimeSnapshot,
  SeasonRead,
  ServerAsset,
  ServerType,
  ThemeSearchResult,
  TitleAssets,
  TmdbCollectionResult,
  TmdbItemPreview,
  TmdbItemResult,
  WebSocketEvents,
} from "../../generated/rest/types.gen";

/** The lines a job log holds, in order. */
export function loggedLines(feed: JobLogFeed): JobLogEntry[] {
  return [...feed.lines.entries()].toSorted(([a], [b]) => a - b).map(([, entry]) => entry);
}

export function logEntry(
  outcome: JobOutcome,
  target: string,
  reason: string,
  at = "2026-01-01T12:00:00Z",
  server: MediaServerRead | null = null,
): JobLogEntry {
  return {
    outcome,
    target,
    reason,
    at,
    server_id: server?.id ?? null,
    server: server?.title ?? null,
    count: 1,
  };
}

/** The configured media servers, numbered from 1 and named after their kind, lead first. */
export function mediaServers(...types: (ServerType | null)[]): MediaServerRead[] {
  const titles = { plex: "Plex", jellyfin: "Jellyfin", emby: "Emby" } as const;
  return types
    .filter((type): type is ServerType => type !== null)
    .map((type, index) => ({ id: index + 1, title: titles[type], type }));
}

/**
 * One asset, blank unless *overrides* say what is recorded. It is selected,
 * as the backend says, when it names a link, a kept image or a video, and a
 * local file is read from the folder it is delivered to.
 */
export function asset(kind: ServerAsset, overrides: Partial<AssetRead> = {}): AssetRead {
  const recorded: Omit<AssetRead, "selected"> = {
    kind,
    status: "missing",
    needed: true,
    url: null,
    preview_url: null,
    upload_hash: null,
    source: null,
    poster_style: null,
    generated_style: null,
    generated_title_only: false,
    youtube_id: null,
    youtube_id_source: null,
    youtube_title: null,
    youtube_duration: null,
    content_hash: null,
    width: null,
    height: null,
    duration: null,
    file: null,
    deliveries: [],
    ...overrides,
  };
  const { file, content_hash } = recorded;
  return {
    ...recorded,
    selected: !!(recorded.url || recorded.upload_hash || recorded.youtube_id),
    deliveries:
      file && recorded.deliveries.length === 0
        ? [
            {
              server_id: null,
              channel: "file",
              delivered: content_hash === file.hash,
              present: true,
            },
          ]
        : recorded.deliveries,
  };
}

/** *owner* with one of its assets changed as *overrides* say. */
export function withAsset<T extends { assets: TitleAssets }>(
  owner: T,
  kind: keyof TitleAssets,
  overrides: Partial<AssetRead>,
): T {
  const current = owner.assets[kind];
  return {
    ...owner,
    assets: { ...owner.assets, [kind]: asset(current.kind, { ...current, ...overrides }) },
  };
}

/** The file an asset's owner keeps in its folder, named by its hash. */
export function assetFile(hash: string, overrides: Partial<AssetFileRead> = {}): AssetFileRead {
  return { hash, fingerprint: null, width: null, height: null, duration: null, ...overrides };
}

/** What a test records of a title's or collection's assets, by kind. */
export type AssetOverrides = { [K in keyof TitleAssets]?: Partial<AssetRead> };

/** A title's or collection's poster, background and theme. */
function titleAssets(overrides: AssetOverrides = {}): TitleAssets {
  return {
    poster: asset("poster", overrides.poster),
    background: asset("background", overrides.background),
    theme: asset("theme", overrides.theme),
  };
}

/**
 * A library title. A test names its copy on server 1 with ``library_id`` and
 * ``server_item_id``, which replace any ``copies`` given, or passes ``copies`` itself.
 */
export function mediaItem(
  overrides: Omit<Partial<MediaItemRead>, "assets"> & {
    assets?: AssetOverrides;
    library_id?: string | null;
    server_item_id?: string | null;
  } = {},
): MediaItemRead {
  const { library_id: libraryId, server_item_id: serverItemId, assets, ...rest } = overrides;
  const copies =
    serverItemId || libraryId
      ? [{ server_id: 1, server_item_id: serverItemId ?? "", library_id: libraryId ?? "" }]
      : (rest.copies ?? []);
  return {
    art_status: "missing",
    catalog_entry_key: null,
    created_at: null,
    directors: [],
    has_incorrect_aspect_ratio: false,
    id: 1,
    imdb_id: null,
    last_matched_at: null,
    last_synced_at: null,
    folder_path: null,
    media_type: "movie",
    monitored: true,
    catalog_complete: false,
    catalog_themerrdb: false,
    catalog_ids: null,
    catalog_selections: null,
    metadata_issues: [],
    season_posters_status: "missing",
    server_poster_version: null,
    server_background_version: null,
    season_posters_sources: [],
    season_posters_width: null,
    server_added_at: null,
    server_removed_at: null,
    studio: null,
    sort_title: null,
    title: "Test Item",
    tmdb_id: null,
    tmdb_collection_id: null,
    library_collection_id: null,
    tvdb_id: null,
    year: null,
    youtube_id_overturedb: null,
    youtube_id_themerrdb: null,
    ...rest,
    // Derived as the API derives them, from what the test gives.
    has_folder: Boolean(rest.folder_path),
    library_ids: [...new Set(copies.map((copy) => copy.library_id))],
    assets: titleAssets(assets),
    copies,
  };
}

/** Library list item fixture matching `mediaItem` overrides. */
export function mediaSummary(overrides: Parameters<typeof mediaItem>[0] = {}): MediaItemSummary {
  return mediaItem(overrides);
}

export function season(
  overrides: Omit<Partial<SeasonRead>, "poster"> & { poster?: Partial<AssetRead> } = {},
): SeasonRead {
  const { poster, ...rest } = overrides;
  return {
    episode_count: 1,
    id: 1,
    last_matched_at: null,
    folder_path: null,
    media_item_id: 1,
    season_num: 1,
    title: null,
    server_poster_version: null,
    ...rest,
    poster: asset("season_poster", poster),
  };
}

/** The detail page of a stored title whose full record has loaded. */
export function itemSubject(item: MediaItemRead): DetailSubject {
  return { kind: "item", shown: item, item };
}

export function collection(
  overrides: Omit<Partial<CollectionRead>, "assets"> & { assets?: AssetOverrides } = {},
): CollectionRead {
  const { assets, ...rest } = overrides;
  return {
    contributed_style: "individual",
    generated_value: null,
    // Overture manages what it creates; only server imports start unmanaged.
    managed: true,
    sync_failed: false,
    last_rule_sync: null,
    kind: "regular",
    withheld: false,
    below_minimum: false,
    server_background_version: null,
    sort_title: null,
    // Every collection Overture manages belongs to a group.
    collection_group: "Films",
    has_incorrect_aspect_ratio: false,
    home_order: null,
    art_status: "missing",
    order_type: "release.asc",
    child_count: 0,
    id: 1,
    tmdb_collection_id: null,
    catalog_complete: false,
    catalog_themerrdb: false,
    catalog_selections: null,
    metadata_issues: [],
    library_ids: ["1"],
    media_types: ["movie"],
    monitored: false,
    server_added_at: null,
    copies: [],
    summary: null,
    server_poster_version: null,
    title: "Test Collection",
    ...rest,
    assets: titleAssets(assets),
  };
}

export function collectionRule(overrides: Partial<CollectionRuleRead> = {}): CollectionRuleRead {
  return {
    active_end_mmdd: null,
    active_start_mmdd: null,
    auto_art: null,
    auto_match_theme: null,
    backgrounds: null,
    themes: null,
    generated_style: null,
    generated_title_only: null,
    overturedb_posters: null,
    libraries: [
      {
        library_id: "1",
        criteria: {
          mode: "all",
          conditions: [
            {
              kind: "source",
              operator: "is",
              source: { type: "mdblist", identifiers: ["user/list"] },
            },
          ],
          groups: [],
        },
      },
    ],
    collection_filtering: null,
    collection_mode: null,
    delete_below_minimum: null,
    delete_when_inactive: null,
    last_error: null,
    last_synced_at: null,
    limit: null,
    minimum_items: null,
    order_type: null,
    smart: false,
    sort_title_format: null,
    summary_format: null,
    request_missing: null,
    member_label: null,
    arr_tag: null,
    home_order: null,
    source_summary: null,
    sync_mode: null,
    visible_home: null,
    visible_library: null,
    visible_shared: null,
    ...overrides,
  };
}

/** A set as a new one starts, with *overrides*. */
/** What became of a collection or set to create: by default, collection 12 joined "Films". */
export function addedCollection(overrides: Partial<AddedCollection> = {}): AddedCollection {
  return {
    name: "Saga",
    group: "Films",
    collection_id: 12,
    error: null,
    art_error: null,
    ...overrides,
  };
}

export function collectionGenerator(
  overrides: Partial<CollectionGeneratorOutput> = {},
): CollectionGeneratorOutput {
  return { ...structuredClone(DEFAULT_GENERATOR), ...overrides };
}

/** A dimension a set can split by. */
export function dimension(
  overrides: Partial<CollectionDimensionRead> &
    Pick<CollectionDimensionRead, "dimension" | "label">,
): CollectionDimensionRead {
  return {
    title_format: "{value}",
    strip_prefix: "",
    strip_suffix: "",
    order_type: null,
    ...overrides,
  };
}

/** What Plex offers movie collections, as the backend describes it. */
export function collectionCapabilities(
  overrides: Partial<CollectionCapabilities> = {},
): CollectionCapabilities {
  const text = [
    "is",
    "is_not",
    "contains",
    "does_not_contain",
    "starts_with",
    "ends_with",
  ] as const;
  const numbers = ["is", "is_not", "gt", "gte", "lt", "lte"] as const;
  return {
    server_types: ["plex"],
    spans_libraries: false,
    orders: ["custom", "release.asc", "release.desc", "title.asc", "critic_rating.desc"],
    smart_orders: ["release.asc", "release.desc", "title.asc", "critic_rating.desc"],
    fields: [
      {
        field: "title",
        label: "Title",
        kind: "text",
        operators: [...text],
        smart_operators: [...text],
        local: true,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: true,
      },
      {
        field: "genre",
        label: "Genre",
        kind: "tag",
        operators: ["is", "is_not"],
        smart_operators: ["is", "is_not"],
        local: true,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: true,
      },
      {
        field: "year",
        label: "Year",
        kind: "number",
        operators: [...numbers],
        smart_operators: [...numbers],
        local: true,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: false,
      },
      {
        field: "added",
        label: "Date added",
        kind: "date",
        operators: ["in_last", "not_in_last", "before", "after"],
        smart_operators: ["in_last", "not_in_last", "before", "after"],
        local: true,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: false,
      },
      {
        field: "unplayed",
        label: "Unplayed",
        kind: "boolean",
        operators: ["is", "is_not"],
        smart_operators: ["is", "is_not"],
        local: true,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: false,
      },
      {
        field: "hdr",
        label: "HDR",
        kind: "boolean",
        operators: ["is", "is_not"],
        smart_operators: ["is", "is_not"],
        local: false,
        smart: true,
        choices: [],
        by_id: false,
        ignores_case: false,
      },
    ],
    sources: [
      { type: "tmdb_collection", label: "TMDB franchise", unavailable: null },
      { type: "tmdb_list", label: "TMDB list", unavailable: null },
      { type: "tmdb_item", label: "TMDB title list", unavailable: null },
      { type: "tmdb_person", label: "TMDB person", unavailable: null },
      { type: "mdblist", label: "MDBList", unavailable: null },
      { type: "radarr_tag", label: "Radarr tags", unavailable: null },
      {
        type: "sonarr_tag",
        label: "Sonarr tags",
        unavailable: "Sonarr tags select shows only",
      },
    ],
    dimensions: [
      dimension({ dimension: "decade", label: "Decades", title_format: "{value}s" }),
      dimension({ dimension: "genre", label: "Genres" }),
      dimension({
        dimension: "franchise",
        label: "TMDB franchises",
        strip_prefix: "The ",
        strip_suffix: " Collection",
        order_type: "release.asc",
      }),
      dimension({ dimension: "custom", label: "Custom" }),
    ],
    charts: ["popular", "top_rated", "trending_week"],
    ...overrides,
  };
}

/** What criteria of a Plex movie library test. */
export function criteriaTarget(overrides: Partial<CriteriaTarget> = {}): CriteriaTarget {
  const { fields, sources } = collectionCapabilities();
  return {
    fields,
    sources,
    mediaType: "movie",
    libraryId: "movies",
    scope: "Movies on Plex",
    ...overrides,
  };
}

export function collectionDetail(
  overrides: Omit<Partial<CollectionDetail>, "assets"> & { assets?: AssetOverrides } = {},
): CollectionDetail {
  const { assets, ...rest } = overrides;
  return {
    ...collection({ assets }),
    effective_sync_mode: "sync",
    rule: collectionRule(),
    catalog_entry_key: null,
    lists_missing: false,
    member_ids: [],
    theme_unavailable: null,
    youtube_id_overturedb: null,
    youtube_id_themerrdb: null,
    ...rest,
  };
}

export function catalogEntry(overrides: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    media_type: "movie",
    no_theme: false,
    title: "Alien",
    year: 1979,
    tmdb_id: 348,
    tvdb_id: null,
    imdb_id: "tt0078748",
    poster_url: null,
    poster_url_individual: null,
    poster_url_matte: null,
    poster_url_overlay: null,
    background_url: null,
    youtube_id_overturedb: null,
    youtube_id_themerrdb: null,
    seasons: null,
    ...overrides,
  };
}
export function catalogDetail(overrides: Partial<CatalogEntryDetail> = {}): CatalogEntryDetail {
  return {
    entry_key: "tmdb-348",
    entry: catalogEntry(),
    draft: null,
    draft_issue: null,
    library_item_id: null,
    library_collection_id: null,
    local_art: {},
    ...overrides,
  };
}
export function catalogRow(overrides: Partial<CatalogEntryRow> = {}): CatalogEntryRow {
  // A row carries the one poster its list shows, never each style's.
  const {
    seasons: _seasons,
    poster_url_individual: _individual,
    poster_url_matte: _matte,
    poster_url_overlay: _overlay,
    ...entry
  } = catalogEntry();
  return {
    ...entry,
    entry_key: "tmdb-348",
    poster_preview_url: null,
    season_posters: 0,
    has_draft: false,
    library_item_id: null,
    library_collection_id: null,
    local_art: {},
    ...overrides,
  };
}

/** A TMDB search result as its filters and sorts see it, held nowhere unless overridden. */
export function tmdbRow(overrides: Partial<TmdbRow> = {}): TmdbRow {
  return {
    title: "Alien",
    year: 1979,
    rank: 0,
    in_library: false,
    in_overturedb: false,
    ...overrides,
  };
}

/** A list of movies with every feature on, as the filters see it. */
export function filterContext<S extends FilterScope>(
  scope: S,
  overrides: Partial<FilterContext<S>> = {},
): FilterContext<S> {
  return {
    scope,
    source: scope === "overturedb" ? "overturedb" : "library",
    mode: scope === "collections" ? "collections" : "items",
    tab: "movie",
    catalogEnabled: true,
    plex: true,
    hasServers: true,
    members: new Set(),
    customFilter: null,
    ...overrides,
  };
}

export function themeSearchResult(overrides: Partial<ThemeSearchResult> = {}): ThemeSearchResult {
  return {
    channel: null,
    duration: null,
    id: "abc123_DEF0",
    title: "Theme",
    ...overrides,
  };
}

/** A TMDB title as the preview route answers, not stored yet. */
/** A title TMDB found, which the library and the catalog lack. */
export function tmdbResult(
  tmdbId: number,
  overrides: Partial<TmdbItemResult> = {},
): TmdbItemResult {
  return {
    kind: "item",
    media_type: "movie",
    tmdb_id: tmdbId,
    title: `Film ${tmdbId}`,
    year: 1979,
    poster_url: null,
    poster_preview_url: null,
    existing_item_id: null,
    catalog_entry_key: null,
    ...overrides,
  };
}

/** A collection TMDB found. */
export function tmdbCollectionResult(tmdbId: number): TmdbCollectionResult {
  return {
    kind: "collection",
    tmdb_id: tmdbId,
    title: `Saga ${tmdbId}`,
    poster_url: null,
    poster_preview_url: null,
  };
}

export function tmdbPreview(overrides: Partial<TmdbItemPreview> = {}): TmdbItemPreview {
  return {
    background_url: null,
    existing_item_id: null,
    imdb_id: null,
    media_type: "movie",
    poster_preview_url: null,
    poster_url: null,
    seasons: [],
    title: "The Matrix",
    tmdb_id: 603,
    tvdb_id: null,
    year: 1999,
    youtube_id_overturedb: null,
    youtube_id_themerrdb: null,
    ...overrides,
  };
}

export function catalogStatus(overrides: Partial<CatalogStatus> = {}): CatalogStatus {
  return {
    enabled: true,
    repo_url: "https://github.com/AutoGitr/OvertureDB",
    catalog_url: "https://AutoGitr.github.io/OvertureDB/catalog.jsonl.gz",
    last_synced_at: null,
    last_status: "never_synced",
    last_stats: null,
    next_run: null,
    ...overrides,
  };
}

/** A realtime message, its payload typed by its event. */
export function wsMessage<E extends LiveEvent["event"]>(
  event: E,
  data: WebSocketEvents[E],
  sequence = 1,
  epoch = "epoch-1",
): LiveEvent<E> {
  // TypeScript cannot narrow the message union by a generic event name.
  return { epoch, sequence, event, data };
}

export function realtimeSnapshot(overrides: Partial<RealtimeSnapshot> = {}): RealtimeSnapshot {
  return {
    epoch: "epoch-1",
    sequence: 0,
    server_time: "2026-01-01T12:00:00Z",
    jobs: [],
    downloads: [],
    catalog_status: catalogStatus(),
    media_servers: [{ server_id: 1, title: "Plex", state: "reachable", message: "" }],
    // The version this build is, as Vite's define and Playwright both read it.
    app_version: packageJson.version,
    timezone: "UTC",
    ...overrides,
  };
}

/** A download of one item's poster. */
export function itemDownload(
  id: string,
  mediaItemId: number,
  status: DownloadStatus,
  overrides: Partial<DownloadEvent> = {},
): DownloadEvent {
  return {
    percent: null,
    stage: null,
    step: null,
    steps: null,
    unchanged: false,
    id,
    status,
    target: {
      asset: "poster",
      media_item_id: mediaItemId,
      season_id: null,
      collection_id: null,
      title: "Alien",
      source: "TMDB",
    },
    error: null,
    ...overrides,
  };
}

export function appSettings(overrides: Partial<AppSettingsRead> = {}): AppSettingsRead {
  return {
    ...DEFAULT_APP_SETTINGS,
    // Groups are optional unless a test is about requiring them.
    media_servers: mediaServers("plex"),
    tmdb_configured: false,
    mdblist_configured: false,
    radarr_configured: false,
    sonarr_configured: false,
    collection_themes_unavailable: null,
    art_download_workers: 1,
    theme_download_workers: 1,
    updated_at: null,
    ...overrides,
  };
}

export function artCandidate(overrides: Partial<ArtCandidate> = {}): ArtCandidate {
  return {
    art_type: "poster",
    creator: null,
    generated: null,
    hamming: null,
    height: 1500,
    in_set: false,
    iso_639_1: null,
    perfect_match: false,
    poster_style: null,
    preview_url: null,
    source: "tmdb",
    title_only: false,
    title: null,
    url: "https://images.test/poster.jpg",
    width: 1000,
    ...overrides,
  };
}

export function artMatchResponse(overrides: Partial<ArtMatchResponse> = {}): ArtMatchResponse {
  return {
    matches: [],
    status: "No match - nothing within distance 3 of the local file",
    ...overrides,
  };
}

export function assetsSchedule(overrides: Partial<AssetsScheduleRead> = {}): AssetsScheduleRead {
  return {
    id: 5,
    kind: "assets",
    name: "Nightly",
    enabled: true,
    cron_expression: "0 4 * * *",
    next_run: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    last_run_at: null,
    last_run: null,
    run_status: "idle",
    waiting_for: null,
    config: {
      library_ids: ["1"],
      item_ids: null,
      collection_ids: null,
      collection_groups: null,
      all_collections: false,
      skip_recent_val: 4,
      skip_recent_unit: "days",
      include_unmonitored: true,
      art: {
        art_types: ["background"],
        source_order: ["overturedb", "current_selection"],
        threshold: 5,
      },
      themes: null,
    },
    ...overrides,
  };
}

/**
 * What an event of a run says besides *overrides*: a run that ended says when,
 * and a line it logs is counted as the run's first.
 */
export function jobEvent(
  kind: JobKind,
  status: LifecycleStatus,
  overrides: Partial<JobEvent>,
): JobEvent {
  const logged = overrides.log ? { [overrides.log.outcome]: 1 } : {};
  return {
    kind,
    status,
    error: null,
    run_id: "run",
    started_at: "2026-01-01T00:00:00Z",
    finished_at: status === "started" || status === "progress" ? null : "2026-01-01T00:05:00Z",
    done: 0,
    total: null,
    read: 0,
    settled: 0,
    results_total: overrides.results?.length ?? 0,
    results: [],
    log: null,
    schedule: null,
    log_outcomes: logged,
    log_targets: logged,
    log_servers: {},
    ...overrides,
  };
}

export function syncEvent(status: LifecycleStatus, overrides: Partial<JobEvent> = {}): JobEvent {
  return jobEvent("sync", status, overrides);
}

export function assetsArtEvent(
  status: LifecycleStatus,
  overrides: Partial<JobEvent> = {},
): JobEvent {
  return jobEvent("assets_art", status, overrides);
}

export function assetsThemesEvent(
  status: LifecycleStatus,
  overrides: Partial<JobEvent> = {},
): JobEvent {
  return jobEvent("assets_themes", status, overrides);
}

/** An event bringing `results`, which are all the run found unless `results_total` says more. */
export function renamerEvent(status: LifecycleStatus, overrides: Partial<JobEvent> = {}): JobEvent {
  return jobEvent("renamer", status, overrides);
}

export function auditEvent(status: LifecycleStatus, overrides: Partial<JobEvent> = {}): JobEvent {
  return jobEvent("audit", status, overrides);
}

export function auditFixEvent(
  status: LifecycleStatus,
  overrides: Partial<JobEvent> = {},
): JobEvent {
  return jobEvent("audit_fix", status, overrides);
}

export function auditResult(overrides: Partial<AuditResult> = {}): AuditResult {
  return {
    kind: "art",
    item_id: 1,
    collection_id: null,
    season_id: null,
    media_type: "movie",
    season_num: null,
    art_type: "poster",
    status: "phash_mismatch",
    title: "Alien",
    local_path: null,
    server_image_present: null,
    hamming: null,
    reason: null,
    local_duration: null,
    server_duration: null,
    server_id: 1,
    server: "Plex",
    server_item_id: null,
    theme_id: null,
    refreshed: null,
    refresh_error: null,
    ...overrides,
  };
}

export function assetIssue(overrides: Partial<AssetIssue> = {}): AssetIssue {
  return {
    folder: "/media/Movie",
    current_path: "/media/Movie/cover.jpg",
    current_filename: "cover.jpg",
    suggested_path: "/media/Movie/poster.jpg",
    suggested_filename: "poster.jpg",
    type: "poster",
    conflict: false,
    width: 1000,
    height: 1500,
    conflict_with: null,
    season_num: null,
    potential_false_positive: false,
    renamed: null,
    deleted: null,
    rename_error: null,
    ...overrides,
  };
}

/**
 * A preset as the gallery lists it: the set "Decades" and the collection
 * "Christmas", filled in for the libraries "movies" and "other".
 */
export function holidayPreset(): PresetListing {
  const criteria: FilterGroupOutput = {
    mode: "all",
    conditions: [{ kind: "field", field: "genre", operator: "is", value: "Holiday" }],
    groups: [],
  };
  return {
    id: "holidays",
    preset: {
      id: "holidays",
      title: "Holidays",
      description: "Holiday titles.",
      category: "seasonal",
      tags: [],
      media_types: ["movie"],
    },
    items: [
      {
        kind: "set",
        name: "Decades",
        addition: {
          kind: "set",
          group: "Decades",
          policy: {
            ...DEFAULT_GROUP_POLICY,
            minimum_items: 3,
            generator: collectionGenerator({ library_ids: ["movies", "other"] }),
          },
          source: { name: "Decades" } as PortableGroupOutput,
          preset_id: "holidays",
        },
      },
      {
        kind: "collection",
        name: "Christmas",
        addition: {
          kind: "collection",
          title: "Christmas",
          collection_group: "Holidays",
          tmdb_collection_id: null,
          rule: {
            ...DEFAULT_COLLECTION_RULE,
            active_start_mmdd: "12-01",
            active_end_mmdd: "12-26",
            sort_title_format: "{{Christmas}}",
            libraries: [
              { library_id: "movies", criteria },
              { library_id: "other", criteria },
            ],
          },
          source: { title: "Christmas" } as PortableCollectionOutput,
          source_group: { name: "Holidays", minimum_items: 2 } as PortableGroupOutput,
          preset_id: "holidays",
        },
      },
    ],
    setup: ["Set TMDB_READ_ACCESS_TOKEN to use TMDB"],
  };
}
