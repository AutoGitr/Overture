import type { ArtType, CollectionPosterStyle, MediaItemRead } from "../../generated/rest/types.gen";
import type { CatalogContext } from "./catalogDraft";

/** The artwork slot a panel saves into: of a stored item, or of a TMDB title. */
export type ArtSlotTarget =
  | {
      kind: "catalog";
      artType: ArtType;
      catalog: CatalogContext;
      seasonNum: number | null;
    }
  | {
      kind: "item";
      artType: ArtType;
      itemId: number;
      seasonNum: number | null;
      seasonId: number | null;
    }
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
