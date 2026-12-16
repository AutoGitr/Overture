import { createMutation } from "@tanstack/svelte-query";
import {
  discardCatalogDraftMutation,
  saveCatalogDraftMutation,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CatalogDraftUpdate,
  CatalogEntry,
  CatalogEntryDetail,
  TmdbSeasonPreview,
} from "../../generated/rest/types.gen";
import { storeCatalogDetail } from "../rest/cache";
import type { CatalogTarget } from "../rest/cache";
import { createNotifier } from "../stores/notificationState.svelte";
import type { collectionPosterField } from "../utils/collections/collectionPosters";
import { errorMessage } from "../utils/errors";

/** The entry field a catalog poster tab shows and edits. */
type CatalogPosterField = "poster_url" | ReturnType<typeof collectionPosterField>;

export type CatalogContext = {
  detail: CatalogEntryDetail;
  entry: CatalogEntry;
  /** A collection's poster of the style the catalog view shows, else the poster. */
  posterField: CatalogPosterField;
  target: CatalogTarget;
  draft: CatalogDraft;
  seasons: TmdbSeasonPreview[];
};

/** Persist catalog choices without applying them to the media library. */
export class CatalogDraft {
  private readonly saveRequest = createMutation(() => saveCatalogDraftMutation());
  private readonly discardRequest = createMutation(() => discardCatalogDraftMutation());
  private readonly feedback = createNotifier();

  private readonly target: () => CatalogTarget | null;

  constructor(target: () => CatalogTarget | null) {
    this.target = target;
  }

  get busy() {
    return this.saveRequest.isPending || this.discardRequest.isPending;
  }

  async save(body: CatalogDraftUpdate): Promise<boolean> {
    const target = this.target();
    if (!target || this.busy) return false;
    this.feedback.clear();
    try {
      const detail = await this.saveRequest.mutateAsync({ path: target, body });
      storeCatalogDetail(target, detail);
      this.feedback.success("Saved to the OvertureDB draft.");
      return true;
    } catch (error) {
      this.feedback.error(errorMessage(error, "Draft could not be saved"));
      return false;
    }
  }

  async discard(): Promise<void> {
    const target = this.target();
    if (!target || this.busy) return;
    this.feedback.clear();
    try {
      const detail = await this.discardRequest.mutateAsync({ path: target });
      storeCatalogDetail(target, detail);
      this.feedback.success("Discarded the OvertureDB draft.");
    } catch (error) {
      this.feedback.error(errorMessage(error, "Draft could not be discarded"));
    }
  }
}
