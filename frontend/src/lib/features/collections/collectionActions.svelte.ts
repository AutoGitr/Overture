import { createMutation } from "@tanstack/svelte-query";
import {
  getCollectionOptions,
  setCollectionThemeMutation,
  setCollectionMonitoredMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { CollectionRead } from "../../../generated/rest/types.gen";
import { queryClient } from "../../rest/queryClient";
import { downloadStageLabel, downloadState } from "../../stores/downloadState.svelte";
import { createNotifier } from "../../stores/notificationState.svelte";
import { AssetRemover } from "../assetRemoval";
import { collectionPageRecord } from "../advanceRecords";
import { advance, beginAutoAdvance } from "../autoAdvance";

/** Collection asset actions shared by the header and the active section. */
export class CollectionActions {
  private readonly feedback = createNotifier();
  private readonly artRemover = new AssetRemover();
  private readonly themeRemover = new AssetRemover();
  private readonly setThemeRequest = createMutation(() => setCollectionThemeMutation());
  private readonly setMonitoredRequest = createMutation(() => setCollectionMonitoredMutation());
  private chosen = $state<{ collectionId: number; videoId: string } | null>(null);

  private readonly current: () => CollectionRead;

  constructor(current: () => CollectionRead) {
    this.current = current;
  }

  private get themeJob() {
    return downloadState.getCollectionJob(this.current().id);
  }
  get activeThemeJob() {
    const job = this.themeJob;
    return job?.status === "running" ? job : null;
  }
  get themeBusy() {
    return (
      this.setThemeRequest.isPending || !!this.activeThemeJob || this.themeJob?.status === "pending"
    );
  }
  get uploading() {
    return this.themeBusy || !!this.themeRemover.removing;
  }
  get uploadingVideoId() {
    return this.themeBusy && this.chosen?.collectionId === this.current().id
      ? this.chosen.videoId
      : null;
  }
  get uploadProgressLabel() {
    return this.activeThemeJob ? downloadStageLabel(this.activeThemeJob) : "";
  }
  get monitoring() {
    return this.setMonitoredRequest.isPending;
  }

  async toggleMonitored() {
    if (this.monitoring) return;
    const target = this.current();
    await this.feedback.attempt("Toggle monitored failed", async () => {
      const { monitored } = await this.setMonitoredRequest.mutateAsync({
        path: { collection_id: target.id },
        body: { monitored: !target.monitored },
      });
      // The button shows the new state without waiting for the collection to be read again.
      queryClient.setQueryData(
        getCollectionOptions({ path: { collection_id: target.id } }).queryKey,
        (shown) => shown && { ...shown, monitored },
      );
    });
  }

  async selectTheme(videoId: string): Promise<boolean> {
    if (this.uploading) return false;
    const target = this.current();
    this.chosen = { collectionId: target.id, videoId };
    this.feedback.clear();
    const context = beginAutoAdvance();
    return this.feedback.attempt("Upload failed", async () => {
      const result = await this.setThemeRequest.mutateAsync({
        body: { youtube_id: videoId },
        path: { collection_id: target.id },
      });
      // An inactive collection keeps the choice; the sync that restores it downloads it.
      if (result.job_id) {
        downloadState.trackQueued(result.job_id, {
          asset: "theme",
          collection_id: target.id,
          title: target.title,
        });
      }
      await advance(context, "theme", () => collectionPageRecord(target.id));
    });
  }

  get clearingArt() {
    return !!this.artRemover.removing;
  }

  async clearArt(asset: "poster" | "background" | "art") {
    const collection = this.current();
    await this.artRemover.remove([collection], { asset, collection_ids: [collection.id] }, () =>
      asset === "art" ? "its art" : `the ${asset}`,
    );
  }

  async clearTheme() {
    if (this.uploading) return;
    const collection = this.current();
    await this.themeRemover.remove(
      [collection],
      { asset: "theme", collection_ids: [collection.id] },
      () => "the collection theme",
    );
  }
}
