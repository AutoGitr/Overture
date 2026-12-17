import type { ArtType, CollectionPosterStyle, MediaItemRead } from "../../generated/rest/types.gen";
import type { CatalogContext } from "./catalogDraft";
import { upsertLibraryItem } from "../rest/cache";
import type { beginAutoAdvance } from "./autoAdvance";
import { handleFirstSelectionAdvance, type FirstSelection } from "./autoAdvance";

/** The artwork slot a panel saves into: of a stored item, or of a TMDB title. */
export type ArtSlotTarget =
  | {
      kind: "catalog";
      artType: ArtType;
      catalog: CatalogContext;
      seasonNum: number | null;
    }
  | { kind: "item"; artType: ArtType; itemId: number; seasonId: number | null }
  | {
      kind: "tmdb";
      artType: ArtType;
      mediaType: MediaItemRead["media_type"];
      tmdbId: number;
      seasonNum: number | null;
    };

export type CollectionArtTarget = {
  kind: "collection";
  artType: "poster" | "background";
  collectionId: number;
  tmdbId: number | null;
  /** What a poster chosen next is contributed to OvertureDB as, by its settings. */
  contributedStyle: CollectionPosterStyle;
};

/**
 * Show the item a TMDB title's first selection stored: in the library at
 * once, and in the detail view as auto-advance decides. Nothing moves if the
 * user has navigated away meanwhile.
 */
export async function openPersistedItem(
  item: MediaItemRead,
  selection: FirstSelection,
  context: ReturnType<typeof beginAutoAdvance>,
): Promise<void> {
  upsertLibraryItem(item);
  await handleFirstSelectionAdvance(item, selection, context);
}
