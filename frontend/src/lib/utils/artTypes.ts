/** The artwork slots and the theme, as the UI names and colours them. */
import type { ArtType, ServerAsset } from "../../generated/rest/types.gen";
import { ITEM_ART_TYPES, SEASON_ART_TYPES } from "../../generated/settings";
import { isOneOf } from "./guards";

/**
 * What of a title, collection or catalog entry is open: its art, where a show
 * has its seasons as a whole or one season's poster, or its theme.
 */
export type Slot = "poster" | "background" | "seasons" | `season:${number}` | "theme";

/** The slot of a title's *artType*, where a show's seasons are chosen by number. */
export function artSlot(artType: ArtType, seasonNum: number | null = null): Slot {
  if (seasonNum !== null) return `season:${seasonNum}`;
  return artType === "season_poster" ? "seasons" : artType;
}

/** The number of the season whose poster *slot* is. */
export function slotSeason(slot: Slot): number | null {
  return slot.startsWith("season:") ? Number(slot.slice("season:".length)) : null;
}

/** The artwork *slot* shows; the theme stands beside the poster. */
export function slotArtType(slot: Slot): ArtType {
  if (slot === "theme") return "poster";
  return slot === "poster" || slot === "background" ? slot : "season_poster";
}

/** The kind of asset each is, which colours it. */
export const ASSET_TONES: Record<ServerAsset, "art" | "theme"> = {
  poster: "art",
  background: "art",
  season_poster: "art",
  theme: "theme",
};

/** Why season artwork is unavailable to a scope without shows. */
export const SEASON_ONLY = "Only shows have season artwork";

export const ART_TYPES = [...ITEM_ART_TYPES, ...SEASON_ART_TYPES] as const;

/** Whether an artwork slot exists only on shows, whose seasons hold it. */
const isSeasonArtType = isOneOf(SEASON_ART_TYPES);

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
