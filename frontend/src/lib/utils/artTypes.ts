/** The artwork slots and the theme, as the UI names and colours them. */
import type { ServerAsset } from "../../generated/rest/types.gen";
import { SEASON_ART_TYPES } from "../../generated/settings";

/** Which of a title's assets a view works on: its artwork or its theme. */
export type AssetMode = "art" | "themes";

export const ASSET_BADGES: Record<ServerAsset, string> = {
  poster: "badge-art",
  background: "badge-art",
  season_poster: "badge-art",
  theme: "badge-theme",
};

/** Why season artwork is unavailable to a scope without shows. */
export const SEASON_ONLY = "Only shows have season artwork";

/** Whether an artwork slot exists only on shows, whose seasons hold it. */
function isSeasonArtType(asset: ServerAsset): boolean {
  return (SEASON_ART_TYPES as readonly ServerAsset[]).includes(asset);
}

/**
 * The chosen assets a job's scope has targets for: none without a selection,
 * and season artwork only when the scope reaches shows.
 */
export function assetsInScope<T extends ServerAsset>(
  assets: readonly T[],
  scope: { hasSelection: boolean; hasShows: boolean },
): T[] {
  return scope.hasSelection
    ? assets.filter((asset) => scope.hasShows || !isSeasonArtType(asset))
    : [];
}
