import type {
  ArtSourceStep,
  ArtType,
  AssetsRequestInput,
  ThemeSourceStep,
} from "../../../generated/rest/types.gen";
import {
  ART_SOURCE_LABELS,
  ASSET_LABELS,
  DEFAULT_ART_SOURCE_ORDER as GENERATED_ART_SOURCE_ORDER,
  MATCH_THRESHOLD_MAX,
  PERFECT_MATCH_ONLY,
  THEME_SOURCE_LABELS,
} from "../../../generated/settings";

import type { JobStatus } from "../../stores/jobLifecycleState.svelte";
import { keysOf } from "../../utils/records";

export type AssetsRequest = AssetsRequestInput;
export type ArtAssetSource = ArtSourceStep;
export type ThemeAssetSource = ThemeSourceStep;

/** How a source order reads: what a slot holds keeps its place among the sources. */
export const SOURCE_ORDER_NOTE =
  "Top to bottom: sources above Current selection may replace what a slot holds; those below only fill empty slots.";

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

/**
 * Every *known* source, those *chosen* in their order. Another follows the one
 * before it in *known*, or leads, so a source an order leaves out sits below
 * Current selection, which leads them.
 */
export function orderedSources<T extends string>(chosen: readonly T[], known: readonly T[]): T[] {
  const ordered = [...chosen];
  let previous: T | undefined;
  for (const source of known) {
    if (!ordered.includes(source)) {
      ordered.splice(previous === undefined ? 0 : ordered.indexOf(previous) + 1, 0, source);
    }
    previous = source;
  }
  return ordered;
}

/** Why each source that cannot be used now cannot be, by its key. */
export type UnavailableSources = Readonly<Partial<Record<string, string>>>;

/** Move `source` to sit just before `target` in a source order. */
export function moveOrderedSource<T extends string>(sourceOrder: T[], source: T, target: T): T[] {
  if (source === target) return sourceOrder;
  const targetIndex = sourceOrder.indexOf(target);
  const reordered = sourceOrder.filter((entry) => entry !== source);
  reordered.splice(targetIndex === -1 ? reordered.length : targetIndex, 0, source);
  return reordered;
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
