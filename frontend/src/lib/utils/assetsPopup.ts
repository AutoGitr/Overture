import type {
  ArtSourceStep,
  ArtType,
  BulkAssetsRequestInput,
  BulkAssetsStopRequest,
  LibrarySectionRead,
  RecentUnit,
  ThemeSourceStep,
} from "../../generated/rest/types.gen";
import {
  ASSET_LABELS,
  CATALOG_SOURCES,
  DEFAULT_ART_SOURCE_ORDER as GENERATED_ART_SOURCE_ORDER,
  DEFAULT_THEME_SOURCE_ORDER as GENERATED_THEME_SOURCE_ORDER,
  MATCH_THRESHOLD_MAX,
  PERFECT_MATCH_ONLY,
} from "../../generated/settings";

import type { JobStatus } from "../stores/jobLifecycleState.svelte";
import { filterAvailableValues, selectedValuesForAll } from "./popupSelection";

export type BulkAssetsRequest = BulkAssetsRequestInput;
export type ArtAssetSource = ArtSourceStep;
export type ThemeAssetSource = ThemeSourceStep;

/** How a source order reads: what a slot holds keeps its place among the sources. */
export const SOURCE_ORDER_NOTE =
  "Top to bottom: sources above Current selection may replace what a slot holds; those below only fill empty slots.";

/** The persisted assets-workflow configuration shared by the popup's panels. */
export type AssetsConfig = {
  selectedLibraries: string[];
  useSidebarItems: boolean;
  /** Every collection Overture manages joins the run. */
  allCollections: boolean;
  /** Collection groups that join the run, when not every collection does. */
  collectionGroups: string[];
  /** Collections that join the run one by one, beside the chosen groups. */
  collectionIds: number[];
  includeUnmonitored: boolean;
  enableArt: boolean;
  enableThemes: boolean;
  artTypes: ArtType[];
  artSourceOrder: ArtAssetSource[];
  selectedArtSources: ArtAssetSource[];
  themeSourceOrder: ThemeAssetSource[];
  selectedThemeSources: ThemeAssetSource[];
  threshold: number;
  skipRecentVal: number;
  skipRecentUnit: RecentUnit;
  scheduleCronExpression: string;
  save: () => void;
};

export const DEFAULT_ART_SOURCE_ORDER: ArtAssetSource[] = [...GENERATED_ART_SOURCE_ORDER];
export const DEFAULT_THEME_SOURCE_ORDER: ThemeAssetSource[] = [...GENERATED_THEME_SOURCE_ORDER];

/** Clamp a stored Assets-run threshold to the range the backend accepts. */
export function clampBulkThreshold(value: number): number {
  return Math.max(PERFECT_MATCH_ONLY, Math.min(MATCH_THRESHOLD_MAX, Math.round(value)));
}

/** Return the combined ids of every movie and show library. */
export function libraryIds(
  movieLibraries: LibrarySectionRead[],
  showLibraries: LibrarySectionRead[],
): string[] {
  return [...movieLibraries, ...showLibraries].map((library) => library.id);
}

/** Restore a stored library selection, dropping libraries that no longer exist. */
export function restoreLibrarySelection(
  movieLibraries: LibrarySectionRead[],
  showLibraries: LibrarySectionRead[],
  storedSelection: string[],
): string[] {
  return filterAvailableValues(storedSelection, libraryIds(movieLibraries, showLibraries));
}

/** Select or deselect every available library. */
export function selectAllLibraries(
  checked: boolean,
  movieLibraries: LibrarySectionRead[],
  showLibraries: LibrarySectionRead[],
): string[] {
  return selectedValuesForAll(checked, libraryIds(movieLibraries, showLibraries));
}

/** Return whether any selected library is a show library. */
export function selectedIncludesShowLibrary(
  selectedLibraries: string[],
  showLibraries: LibrarySectionRead[],
): boolean {
  const showIds = new Set(showLibraries.map((library) => library.id));
  return selectedLibraries.some((id) => showIds.has(id));
}

/**
 * Reorder a stored source order, dropping unknown entries. A missing default
 * follows the one before it in *defaults*, or leads, so a source an order
 * leaves out sits below Current selection, which leads the defaults.
 */
export function normaliseSourceOrder<T extends string>(
  value: string[],
  defaults: readonly T[],
): T[] {
  const valid: ReadonlySet<string> = new Set(defaults);
  const ordered = value.filter((source): source is T => valid.has(source));
  let previous: T | undefined;
  for (const source of defaults) {
    if (!ordered.includes(source)) {
      ordered.splice(previous === undefined ? 0 : ordered.indexOf(previous) + 1, 0, source);
    }
    previous = source;
  }
  return ordered;
}

/** Filter a stored source selection down to known sources, with every *required* one. */
export function normaliseSelectedSources<T extends string>(
  value: string[],
  defaults: readonly T[],
  required: readonly T[],
): T[] {
  const valid: ReadonlySet<string> = new Set(defaults);
  const chosen = value.filter((source): source is T => valid.has(source));
  return [...required.filter((source) => !chosen.includes(source)), ...chosen];
}

/** Whether a source is a curated catalog, which only an enabled OvertureDB provides. */
function isCatalogSource(source: string): boolean {
  return CATALOG_SOURCES.some((catalog) => catalog === source);
}

/** Return the ordered sources that are both selected and currently usable. */
export function enabledSources<T extends string>(
  sourceOrder: T[],
  selectedSources: T[],
  catalogEnabled: boolean,
): T[] {
  return sourceOrder.filter(
    (source) => selectedSources.includes(source) && (!isCatalogSource(source) || catalogEnabled),
  );
}

/** Move `source` to sit just before `target` in a source order. */
export function moveOrderedSource<T extends string>(sourceOrder: T[], source: T, target: T): T[] {
  if (source === target) return sourceOrder;
  const targetIndex = sourceOrder.indexOf(target);
  const reordered = sourceOrder.filter((entry) => entry !== source);
  reordered.splice(targetIndex === -1 ? reordered.length : targetIndex, 0, source);
  return reordered;
}

/** Return whether a source is unavailable (currently catalog sources, when disabled). */
export function sourceDisabled(source: string, catalogEnabled: boolean): boolean {
  return isCatalogSource(source) && !catalogEnabled;
}

/** Return the list of sources that should render as disabled. */
export function disabledSources(catalogEnabled: boolean): readonly string[] {
  return catalogEnabled ? [] : CATALOG_SOURCES;
}

export type BulkAssetsRequestParams = {
  selectedLibraries: string[];
  /** The sidebar's items, which run alone. */
  itemIds?: number[];
  /** The sidebar's collections, which run alone. */
  sidebarCollectionIds?: number[];
  /** Collections chosen one by one beside the libraries; ignored with every collection. */
  collectionIds?: number[];
  /** Collection groups beside the libraries; ignored with every collection. */
  collectionGroups?: string[];
  allCollections?: boolean;
  includeUnmonitored: boolean;
  skipRecentVal: number;
  skipRecentUnit: RecentUnit;
  enableArt: boolean;
  artTypes: ArtType[];
  activeArtSources: ArtAssetSource[];
  threshold: number;
  enableThemes: boolean;
  activeThemeSources: ThemeAssetSource[];
};

/** Build the bulk-assets start request from the current popup configuration. */
export function buildBulkAssetsRequest(params: BulkAssetsRequestParams): BulkAssetsRequest {
  // A sidebar snapshot runs alone; otherwise libraries and collections combine.
  const snapshot = params.itemIds !== undefined || params.sidebarCollectionIds !== undefined;
  const chosen = snapshot || params.allCollections;
  const groups = chosen ? [] : (params.collectionGroups ?? []);
  const collectionIds = snapshot
    ? params.sidebarCollectionIds
    : params.allCollections
      ? undefined
      : params.collectionIds;
  return {
    library_ids: snapshot ? [] : params.selectedLibraries,
    ...(params.itemIds !== undefined && { item_ids: [...params.itemIds] }),
    ...(collectionIds?.length && { collection_ids: [...collectionIds] }),
    ...(!snapshot && params.allCollections && { all_collections: true }),
    ...(groups.length > 0 && { collection_groups: [...groups] }),
    include_unmonitored: params.includeUnmonitored,
    skip_recent_val: params.skipRecentVal,
    skip_recent_unit: params.skipRecentUnit,
    art: params.enableArt
      ? {
          art_types: params.artTypes,
          source_order: params.activeArtSources,
          threshold: params.threshold,
        }
      : null,
    themes: params.enableThemes ? { source_order: params.activeThemeSources } : null,
  };
}

/** Build the bulk-assets stop request for whichever workflows are running. */
export function buildBulkAssetsStopRequest(
  artRunning: boolean,
  themesRunning: boolean,
): BulkAssetsStopRequest {
  return { art: artRunning, themes: themesRunning };
}

/** The parts of an art or theme job that decide its status label. */
export type WorkflowStatus = {
  status: JobStatus;
  downloading: boolean;
  running: boolean;
  finished_at: string | null;
};

/** Return the human-readable status label for an art/theme workflow with a run. */
export function workflowStatusLabel(job: WorkflowStatus): string {
  if (job.downloading) return "Downloading";
  if (job.running) return "Running";
  if (job.status === "stopped") return "Stopped";
  if (job.status === "failed") return "Failed";
  return job.finished_at ? "Finished" : "Results";
}

/** Render which collections a run covers: every one, the chosen groups and collections, or none. */
export function collectionSummary(
  all: boolean,
  groups: readonly string[] | null | undefined,
  titles: readonly string[] = [],
): string {
  if (all) return "All collections";
  const parts = [
    groups?.length ? `Groups: ${groups.join(", ")}` : "",
    titles.length > 0 ? `Collections: ${titles.join(", ")}` : "",
  ].filter(Boolean);
  return parts.length > 0 ? parts.join("; ") : "None";
}

/** Render a comma-separated summary of sources using the given labels. */
export function sourceSummary(sources: string[], labels: Record<string, string>): string {
  return sources.map((source) => labels[source] || source).join(", ");
}

/** Render a comma-separated summary of art types. */
export function artTypeSummary(types: ArtType[]): string {
  return types.map((type) => ASSET_LABELS[type]).join(", ");
}

/** Render a short "Art + Themes" summary for a schedule's configured workflows. */
export function workflowSummary(config: BulkAssetsRequest): string {
  return [config.art ? "Art" : "", config.themes ? "Themes" : ""].filter(Boolean).join(" + ");
}
