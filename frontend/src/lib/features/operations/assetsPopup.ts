import type {
  ArtSourceStep,
  ArtType,
  AssetsRequestInput,
  AssetsStopRequest,
  LibrarySectionRead,
  RecentUnit,
  ThemeSourceStep,
} from "../../../generated/rest/types.gen";
import {
  ART_SOURCE_LABELS,
  ASSET_LABELS,
  CATALOG_SOURCES,
  DEFAULT_ART_SOURCE_ORDER as GENERATED_ART_SOURCE_ORDER,
  MATCH_THRESHOLD_MAX,
  PERFECT_MATCH_ONLY,
  THEME_SOURCE_LABELS,
} from "../../../generated/settings";

import type { JobStatus } from "../../stores/jobLifecycleState.svelte";
import { keysOf } from "../../utils/records";
import {
  chooseEveryCollection,
  filterAvailableValues,
  selectedValuesForAll,
  type CollectionChoice,
} from "../../utils/popupSelection";

export type AssetsRequest = AssetsRequestInput;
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

/** Every art source a run can use, in the order they are first listed. */
export const ART_SOURCES: readonly ArtAssetSource[] = keysOf(ART_SOURCE_LABELS);
/** The art sources chosen until the user chooses; the others are offered unticked. */
export const DEFAULT_ART_SOURCES: ArtAssetSource[] = [...GENERATED_ART_SOURCE_ORDER];
/** Every theme source a run can use, all of them chosen until the user chooses. */
export const THEME_SOURCES: ThemeAssetSource[] = keysOf(THEME_SOURCE_LABELS);

/** Clamp a stored Assets-run threshold to the range the backend accepts. */
export function clampThreshold(value: number): number {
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
 * Reorder a stored source order, dropping unknown entries. A missing source
 * follows the one before it in *known*, or leads, so a source an order
 * leaves out sits below Current selection, which leads them.
 */
export function normaliseSourceOrder<T extends string>(value: string[], known: readonly T[]): T[] {
  const valid: ReadonlySet<string> = new Set(known);
  const ordered = value.filter((source): source is T => valid.has(source));
  let previous: T | undefined;
  for (const source of known) {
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
  known: readonly T[],
  required: readonly T[],
): T[] {
  const valid: ReadonlySet<string> = new Set(known);
  const chosen = value.filter((source): source is T => valid.has(source));
  return [...required.filter((source) => !chosen.includes(source)), ...chosen];
}

/** Why each source that cannot be used now cannot be, by its key. */
export type UnavailableSources = Readonly<Partial<Record<string, string>>>;

/** The sources that whatever provides them being off makes unavailable. */
export function unavailableSources(on: { catalog: boolean; mediux: boolean }): UnavailableSources {
  return {
    ...(!on.catalog &&
      Object.fromEntries(CATALOG_SOURCES.map((source) => [source, "enable OvertureDB first"]))),
    ...(!on.mediux && { mediux: "turned off in Settings" }),
  };
}

/** Return the ordered sources that are both selected and currently usable. */
export function enabledSources<T extends string>(
  sourceOrder: T[],
  selectedSources: T[],
  unavailable: UnavailableSources,
): T[] {
  return sourceOrder.filter(
    (source) => selectedSources.includes(source) && unavailable[source] === undefined,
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

export type AssetsRequestParams = {
  selectedLibraries: string[];
  /** The sidebar's items, which run alone. */
  itemIds?: number[];
  /** The sidebar's collections, which run alone. */
  sidebarCollectionIds?: number[];
  /** The collections beside the libraries. */
  collections?: CollectionChoice;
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

/** Build the Assets start request from the current popup configuration. */
export function buildAssetsRequest(params: AssetsRequestParams): AssetsRequest {
  // A sidebar snapshot runs alone; otherwise libraries and collections combine.
  const snapshot = params.itemIds !== undefined || params.sidebarCollectionIds !== undefined;
  const { all, groups, ids } = snapshot
    ? { ...chooseEveryCollection(false), ids: params.sidebarCollectionIds ?? [] }
    : (params.collections ?? chooseEveryCollection(false));
  return {
    library_ids: snapshot ? [] : params.selectedLibraries,
    ...(params.itemIds !== undefined && { item_ids: [...params.itemIds] }),
    ...(ids.length > 0 && { collection_ids: [...ids] }),
    ...(all && { all_collections: true }),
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

/** Build the Assets stop request for whichever workflows are running. */
export function buildAssetsStopRequest(
  artRunning: boolean,
  themesRunning: boolean,
): AssetsStopRequest {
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
export function workflowSummary(config: AssetsRequest): string {
  return [config.art ? "Art" : "", config.themes ? "Themes" : ""].filter(Boolean).join(" + ");
}
