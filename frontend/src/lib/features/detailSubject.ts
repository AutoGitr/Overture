import type {
  CatalogEntry,
  MediaItemRead,
  MediaItemSummary,
  SeasonRead,
  TmdbItemPreview,
  TmdbSeasonPreview,
} from "../../generated/rest/types.gen";
import { createSeasonsQuery } from "../rest/queries";
import { catalogKey, itemKey, tmdbKey } from "./advanceRecords";
import type { CatalogContext } from "./catalogDraft";

/** What a detail page shows. */
export type DetailSubject =
  | {
      kind: "item";
      /** The stored title, or the summary that names it while its full record loads. */
      shown: MediaItemRead | MediaItemSummary;
      item: MediaItemRead | null;
    }
  /** A TMDB title, open before its first selection stores it as an item. */
  | { kind: "tmdb"; preview: TmdbItemPreview }
  | { kind: "catalog"; catalog: CatalogContext };

/** The record that names the subject. */
export function subjectRecord(
  subject: DetailSubject,
): MediaItemRead | MediaItemSummary | TmdbItemPreview | CatalogEntry {
  switch (subject.kind) {
    case "item": {
      return subject.shown;
    }
    case "tmdb": {
      return subject.preview;
    }
    case "catalog": {
      return subject.catalog.entry;
    }
  }
}

/** Tells one subject from every other. */
export function subjectKey(subject: DetailSubject): string {
  switch (subject.kind) {
    case "item": {
      return itemKey(subject.shown.id);
    }
    case "tmdb": {
      return tmdbKey(subject.preview.media_type, subject.preview.tmdb_id);
    }
    case "catalog": {
      return catalogKey(subject.catalog.target);
    }
  }
}

/**
 * Observe a subject's seasons: a catalog entry's or a TMDB title's come with
 * it, and a stored show's are loaded.
 */
export function createSubjectSeasons(source: () => DetailSubject) {
  const query = createSeasonsQuery(() => {
    const subject = source();
    return subject.kind === "item" ? subject.item : null;
  });
  return {
    /** The stored show's seasons, for its load state and season IDs. */
    query,
    get seasons(): (SeasonRead | TmdbSeasonPreview)[] {
      const subject = source();
      if (subject.kind === "catalog") return subject.catalog.seasons;
      return subject.kind === "tmdb" ? subject.preview.seasons : (query.data ?? []);
    },
    /** Whether every season is known, as a title that is not stored always is. */
    get loaded(): boolean {
      return source().kind !== "item" || query.isSuccess;
    },
  };
}
