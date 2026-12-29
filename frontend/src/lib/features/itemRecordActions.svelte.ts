import { settingsState } from "../stores/settingsState.svelte";
import { createMutation } from "@tanstack/svelte-query";
import {
  removeItemsMutation,
  setItemsMonitoredMutation,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { ItemArtAsset, MediaItemRead } from "../../generated/rest/types.gen";
import { goToLibrary } from "../router/routes";
import { downloadState } from "../stores/downloadState.svelte";
import { confirmAction, createNotifier } from "../stores/notificationState.svelte";
import { AssetRemover } from "./assetRemoval";

/**
 * What the detail view can do to a stored item's record: remove its art or
 * theme, monitor it or remove it. Changed items arrive over the live connection,
 * so nothing is written to the cache here. Create it during component
 * initialisation.
 */
export class ItemRecordActions {
  readonly #feedback = createNotifier();
  readonly #art = new AssetRemover();
  readonly #theme = new AssetRemover();
  readonly #setMonitored = createMutation(() => setItemsMonitoredMutation());
  readonly #delete = createMutation(() => removeItemsMutation());

  private readonly item: () => MediaItemRead | null;

  constructor(item: () => MediaItemRead | null) {
    this.item = item;
  }

  get clearingArt(): boolean {
    return !!this.#art.removing;
  }

  get themeBusy(): boolean {
    const item = this.item();
    return (
      !!this.#theme.removing ||
      (!!item &&
        downloadState
          .getJobsForItem(item.id)
          .some((job) => job.asset === "theme" && job.status === "running"))
    );
  }

  get monitoring(): boolean {
    return this.#setMonitored.isPending;
  }

  get deleting(): boolean {
    return this.#delete.isPending;
  }

  /** Remove its art of a type, or only the season being viewed, or all of it. */
  async clearArt(asset: ItemArtAsset, seasonId: number | null = null): Promise<void> {
    const item = this.item();
    if (!item) return;
    const what =
      asset === "art"
        ? "all of its art"
        : asset === "season_poster"
          ? `${seasonId === null ? "every" : "the"} season poster`
          : `the ${asset}`;
    await this.#art.remove([item], { asset, item_ids: [item.id], season_id: seasonId }, () => what);
  }

  async clearTheme(): Promise<void> {
    const item = this.item();
    if (!item || this.themeBusy) return;
    await this.#theme.remove([item], { asset: "theme", item_ids: [item.id] }, () => "the theme");
  }

  async toggleMonitored(): Promise<void> {
    const item = this.item();
    if (!item) return;
    await this.#feedback.attempt("Toggle monitored failed", async () => {
      const { item_ids } = await this.#setMonitored.mutateAsync({
        body: { item_ids: [item.id], monitored: !item.monitored },
      });
      if (item_ids.length === 0) this.#feedback.error(`${item.title} is no longer in Overture.`);
    });
  }

  async delete(): Promise<void> {
    const item = this.item();
    if (!item) return;
    const confirmed = await confirmAction({
      title: `Remove ${item.title} from Overture?`,
      message: `Its saved record will be removed. Local files and ${settingsState.serverNames(item.copies.map((copy) => copy.server_id))}'s copy are kept, so it may return after a sync.`,
      confirmLabel: "Remove",
      destructive: true,
    });
    if (!confirmed) return;
    await this.#feedback.attempt("Delete item failed", async () => {
      await this.#delete.mutateAsync({ body: { item_ids: [item.id] } });
      goToLibrary(item.media_type);
    });
  }
}
