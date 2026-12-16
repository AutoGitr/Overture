<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import { listItemsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    BulkItemOperation,
    BulkItemOperationKind,
    BulkItemOperationResult,
  } from "../../../generated/rest/types.gen";
  import { applyBulkItemOperation } from "../../rest/cache";
  import type { FilterState } from "../../utils/sidebar/sidebarFilters";
  import { confirmAction, createNotifier } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { reportBulk, type BulkRequest } from "../../features/bulkOperations";
  import { CollectionMembers } from "../../features/collections/collectionMembers.svelte";
  import { CustomFilterMatch } from "../../features/sidebar/customFilterMatch.svelte";
  import { countOf } from "../../utils/plural";
  import { filterSidebarItems } from "../../utils/sidebar/sidebarDomain";
  import BulkActions from "./BulkActions.svelte";

  /** Operations on every title the filters and search currently match. */
  let {
    filters,
    catalogEnabled,
    request,
  }: {
    /** The filters being edited, not yet applied to the sidebar. */
    filters: FilterState;
    catalogEnabled: boolean;
    request: BulkRequest<BulkItemOperation, BulkItemOperationResult>;
  } = $props();

  const query = createQuery(() => listItemsOptions({ query: { media_type: uiState.sidebarTab } }));
  const customFilter = new CustomFilterMatch(() => ({
    mediaType: uiState.sidebarTab,
    filterId: filters.customFilter,
  }));
  const filteredCollection = new CollectionMembers(() => filters.collectionId);
  const feedback = createNotifier();

  let items = $derived(
    filterSidebarItems({
      items: query.data?.items ?? [],
      filters,
      catalogEnabled,
      collectionMembers: filteredCollection.ids,
      customFilter: customFilter.predicate,
      searchQuery: uiState.searchQuery,
      searchField: uiState.searchField,
      sortField: "title",
      sortDir: "asc",
    }),
  );
  // A media type is named as the records are: "movie" or "show".
  let noun = $derived(uiState.sidebarTab);

  const DOING: Record<BulkItemOperationKind, string> = {
    monitor: "Monitoring",
    unmonitor: "Unmonitoring",
    artwork: "Removing the art of",
    themes: "Removing the themes of",
    delete: "Deleting",
  };
  let progress = $derived.by(() => {
    const body = request.isPending ? request.variables?.body : undefined;
    return body ? `${DOING[body.operation]} ${countOf(body.item_ids.length, noun)}` : null;
  });

  async function change(body: BulkItemOperation) {
    const result = await request.mutateAsync({ body });
    applyBulkItemOperation(result);
    return { ids: result.item_ids, errors: result.errors };
  }

  async function deleteItems() {
    const ids = items.map((item) => item.id);
    const chosen = countOf(ids.length, `filtered ${noun}`);
    await reportBulk(feedback, items, "Bulk operation failed", async () => {
      const confirmed = await confirmAction({
        title: `Delete ${chosen}?`,
        message: `Their saved records will be removed from Overture. Local files and ${settingsState.media_server_name}'s items are kept, so titles still there may return after a sync.`,
        confirmLabel: "Delete",
        destructive: true,
      });
      if (!confirmed) return null;
      const deleted = await change({ item_ids: ids, operation: "delete" });
      return {
        done: `Deleted ${countOf(deleted.ids.length, noun)} from Overture.`,
        errors: deleted.errors,
      };
    });
  }
</script>

<BulkActions
  {noun}
  records={items}
  target={(ids) => ({ item_ids: ids })}
  artNote=", season posters included,"
  ready={query.isSuccess}
  busy={request.isPending}
  {progress}
  {feedback}
  onmonitor={async (monitored, ids) =>
    change({ item_ids: ids, operation: monitored ? "monitor" : "unmonitor" })}
  onremove={async (asset, removal, ids) =>
    change({ item_ids: ids, operation: asset === "art" ? "artwork" : "themes", removal })}
>
  {#snippet children(action)}
    {@render action("Delete from Overture", items.length, deleteItems, "btn-danger")}
  {/snippet}
</BulkActions>
