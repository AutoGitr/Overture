<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import { listItemsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { ItemIds, ItemsMonitored } from "../../../generated/rest/types.gen";
  import type { ListFilter } from "../../features/sidebar/listFilter.svelte";
  import { confirmAction, createNotifier } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import type { AssetRemover } from "../../features/assetRemoval";
  import { reportOutcome, type BulkRequest } from "../../features/bulkOperations";
  import { countOf } from "../../utils/plural";
  import BulkActions from "./BulkActions.svelte";

  /** Operations on every title the filters and search currently match. */
  let {
    filter,
    monitoring,
    removal,
    remover,
  }: {
    /** The filters being edited, not yet applied to the sidebar. */
    filter: ListFilter;
    monitoring: BulkRequest<ItemsMonitored, ItemsMonitored>;
    removal: BulkRequest<ItemIds, ItemIds>;
    remover: AssetRemover;
  } = $props();

  const query = createQuery(() => listItemsOptions({ query: { media_type: uiState.sidebarTab } }));
  const feedback = createNotifier();

  let items = $derived(filter.keep("library", query.data?.items ?? []));
  // A media type is named as the records are: "movie" or "show".
  let noun = $derived(uiState.sidebarTab);

  let progress = $derived.by(() => {
    const removing = removal.isPending && removal.variables?.body;
    if (removing) return `Deleting ${countOf(removing.item_ids.length, noun)}`;
    const change = monitoring.isPending && monitoring.variables?.body;
    if (!change) return null;
    const doing = change.monitored ? "Monitoring" : "Unmonitoring";
    return `${doing} ${countOf(change.item_ids.length, noun)}`;
  });

  async function deleteItems() {
    const ids = items.map((item) => item.id);
    const chosen = countOf(ids.length, `filtered ${noun}`);
    await reportOutcome(feedback, items, "Bulk operation failed", async () => {
      const confirmed = await confirmAction({
        title: `Delete ${chosen}?`,
        message: `Their saved records will be removed from Overture. Local files and ${settingsState.media_server_name}'s items are kept, so titles still there may return after a sync.`,
        confirmLabel: "Delete",
        destructive: true,
      });
      if (!confirmed) return null;
      const { item_ids } = await removal.mutateAsync({ body: { item_ids: ids } });
      return { done: `Deleted ${countOf(item_ids.length, noun)} from Overture.`, errors: {} };
    });
  }
</script>

<BulkActions
  {noun}
  records={items}
  target={(ids) => ({ item_ids: ids })}
  artNote=", season posters included,"
  ready={query.isSuccess}
  busy={monitoring.isPending || removal.isPending || !!remover.removing}
  {progress}
  {remover}
  {feedback}
  onmonitor={async (monitored, ids) => {
    const { item_ids } = await monitoring.mutateAsync({ body: { item_ids: ids, monitored } });
    return { ids: item_ids, errors: {} };
  }}
>
  {#snippet children(action)}
    {@render action("Delete from Overture", items.length, deleteItems, "btn-danger")}
  {/snippet}
</BulkActions>
