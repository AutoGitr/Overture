<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionCapabilitiesOptions,
    listCollectionGroupsOptions,
    listCollectionsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    BulkCollectionOperation,
    BulkCollectionOperationResult,
    CollectionMode,
    CollectionOrder,
  } from "../../../generated/rest/types.gen";
  import { ORDER_LABELS, TEXT_LIMITS } from "../../../generated/settings";
  import { bulkSetCollectionMonitoredInCache } from "../../rest/cache";
  import { sidebarGroup } from "../../router/routes";
  import type { FilterState } from "../../utils/sidebar/sidebarFilters";
  import {
    chooseAction,
    confirmAction,
    createNotifier,
  } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { reportBulk, runBulkCollections, type BulkRequest } from "../../features/bulkOperations";
  import { sortedOrders } from "../../utils/collections/collectionCriteria";
  import { CollectionExport } from "../../features/collections/collectionExport.svelte";
  import { groupOptions } from "../../features/collections/collectionGroups.svelte";
  import { countOf } from "../../utils/plural";
  import type { SelectOption } from "../../utils/selectOptions";
  import { filterSidebarCollections } from "../../utils/sidebar/sidebarDomain";
  import { inCollectionGroup } from "../../utils/sidebar/sidebarShared";
  import BulkActions from "./BulkActions.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import PopupSection from "../ui/PopupSection.svelte";
  import Select from "../ui/Select.svelte";
  import ValueCombobox from "../ui/ValueCombobox.svelte";

  /** Operations on every collection the filters, search and open group match. */
  let {
    filters,
    catalogEnabled,
    request,
  }: {
    /** The filters being edited, not yet applied to the sidebar. */
    filters: FilterState;
    catalogEnabled: boolean;
    request: BulkRequest<BulkCollectionOperation, BulkCollectionOperationResult>;
  } = $props();

  const query = createQuery(() => listCollectionsOptions());
  const capabilities = createQuery(() =>
    getCollectionCapabilitiesOptions({ query: { media_type: uiState.sidebarTab } }),
  );
  const groupsQuery = createQuery(() => listCollectionGroupsOptions());
  const feedback = createNotifier();
  const exporter = new CollectionExport();

  let matched = $derived(
    filterSidebarCollections({
      collections: query.data ?? [],
      filters,
      catalogEnabled,
      searchQuery: uiState.searchQuery,
      searchField: uiState.searchField,
      sortField: "title",
      sortDir: "asc",
    }).filter((collection) => {
      const group = sidebarGroup();
      return group === null || inCollectionGroup(collection, group);
    }),
  );
  // Only adoption applies to collections Overture does not manage; everything else skips them.
  let collections = $derived(matched.filter((collection) => collection.managed));
  let unmanagedCollections = $derived(matched.filter((collection) => !collection.managed));
  let ready = $derived(query.isSuccess);
  let busy = $derived(request.isPending || exporter.busy);
  let progress = $derived.by(() => {
    const body = request.isPending ? request.variables?.body : undefined;
    return body ? `Updating ${countOf(body.collection_ids.length, "collection")}` : null;
  });

  async function change(body: BulkCollectionOperation) {
    const result = await runBulkCollections(body, async (part) =>
      request.mutateAsync({ body: part }),
    );
    return { ids: result.collection_ids, errors: result.errors };
  }

  /** A server-side operation, or exporting the collections as a file. */
  type CollectionOperation = BulkCollectionOperation["operation"] | "export";
  let collectionOperation = $state<CollectionOperation>("set_group");
  // A set's collections leave only with their set, which would make them again.
  let operationTargets = $derived(
    collectionOperation === "adopt"
      ? unmanagedCollections
      : collectionOperation === "delete" || collectionOperation === "orphan"
        ? collections.filter(
            (row) =>
              row.generated_value === null && (collectionOperation === "delete" || !row.withheld),
          )
        : collections,
  );
  /** The group Assign group and Adopt put them in; a new name makes a group of it. */
  let targetGroup = $state("");
  /** Assigning and adopting each name the group, as every managed collection has one. */
  let needsGroup = $derived(
    (collectionOperation === "set_group" || collectionOperation === "adopt") && !targetGroup.trim(),
  );
  const INHERIT_LABEL = "Inherit group or global default";
  const VISIBILITY_OPTIONS: SelectOption<CollectionMode | null>[] = [
    { value: null, label: INHERIT_LABEL },
    { value: "hide", label: "Hide collection" },
    { value: "hide_items", label: "Hide items" },
    { value: "default", label: "Library default" },
    { value: "show_items", label: "Show collection and items" },
  ];
  let targetGroups = $derived(groupOptions((groupsQuery.data ?? []).map((group) => group.name)));
  /** The operations, by label, each disabled while it has no collections to act on. */
  let collectionOperations = $derived.by(() => {
    const operations: SelectOption<CollectionOperation>[] = [
      { value: "export", label: "Export as a file", disabled: collections.length === 0 },
      { value: "adopt", label: "Adopt unmanaged", disabled: unmanagedCollections.length === 0 },
      { value: "orphan", label: "Orphan managed", disabled: collections.length === 0 },
      { value: "set_group", label: "Assign group", disabled: collections.length === 0 },
      { value: "set_order", label: "Set sort", disabled: collections.length === 0 },
      {
        value: "apply_sort_title_format",
        label: "Format sort titles",
        disabled: collections.length === 0,
      },
      ...(capabilities.data?.visibility
        ? [
            {
              value: "set_visibility" as const,
              label: "Set visibility",
              disabled: collections.length === 0,
            },
          ]
        : []),
      { value: "delete", label: "Delete collections", disabled: collections.length === 0 },
    ];
    return operations.toSorted((a, b) => a.label.localeCompare(b.label));
  });
  let orderOptions = $derived<SelectOption<CollectionOrder | null>[]>([
    { value: null, label: INHERIT_LABEL },
    ...sortedOrders(capabilities.data?.orders ?? []).map((entry) => ({
      value: entry,
      label: ORDER_LABELS[entry],
    })),
  ]);
  let template = $state("{title}");
  let visibility = $state<CollectionMode | null>(null);
  let home = $state(false);
  let order = $state<CollectionOrder | null>(null);

  const id = $props.id();

  /** Ask before running the operation; deletion also asks where to delete. */
  async function confirmCollectionOperation(
    operation: BulkCollectionOperation["operation"],
    count: number,
  ): Promise<Partial<Pick<BulkCollectionOperation, "delete_target">> | null> {
    if (operation === "delete") {
      const target = await chooseAction<NonNullable<BulkCollectionOperation["delete_target"]>>({
        title: `Delete ${countOf(count, "filtered collection")}?`,
        message: "Choose where to delete them. Movies, shows and media files are always kept.",
        confirmLabel: "Delete collections",
        destructive: true,
        choices: [
          {
            value: "server",
            label: `From ${settingsState.media_server_name} only`,
            description: "Overture keeps their configuration, so a later sync can recreate them.",
          },
          { value: "both", label: `From Overture and ${settingsState.media_server_name}` },
        ],
      });
      return target ? { delete_target: target } : null;
    }
    const confirmed = await confirmAction({
      title: `Apply to ${countOf(count, "filtered collection")}?`,
      message:
        operation === "orphan"
          ? "Overture stops managing them and lists them under Unmanaged. The media server keeps them as they are."
          : "Apply the chosen operation to every collection matching these filters and the open group.",
      confirmLabel: operation === "orphan" ? "Orphan" : "Apply",
    });
    return confirmed ? {} : null;
  }

  /** What the operation needs besides the collections it applies to. */
  function choices(operation: BulkCollectionOperation["operation"]) {
    switch (operation) {
      case "set_group":
      case "adopt": {
        return { collection_group: targetGroup.trim() };
      }
      case "apply_sort_title_format": {
        return { sort_title_format: template };
      }
      case "set_order": {
        return { order_type: order };
      }
      case "set_visibility": {
        return { collection_mode: visibility, visible_home: home };
      }
      default: {
        return {};
      }
    }
  }

  async function runOperation() {
    const operation = collectionOperation;
    const ids = operationTargets.map((collection) => collection.id);
    if (operation === "export") return exporter.run({ collection_ids: ids }, "collections");
    await reportBulk(feedback, operationTargets, "Collection operation failed", async () => {
      const answer = await confirmCollectionOperation(operation, ids.length);
      if (!answer) return null;
      const changed = await change({
        ...answer,
        ...choices(operation),
        collection_ids: ids,
        operation,
      });
      return {
        done: `Updated ${countOf(changed.ids.length, "collection")}.`,
        errors: changed.errors,
      };
    });
  }
</script>

<BulkActions
  noun="collection"
  records={collections}
  target={(ids) => ({ collection_ids: ids })}
  {ready}
  {busy}
  {progress}
  {feedback}
  onmonitor={async (monitored, ids) => {
    const changed = await change({ collection_ids: ids, operation: "set_monitored", monitored });
    bulkSetCollectionMonitoredInCache(changed.ids, monitored);
    return changed;
  }}
  onremove={async (asset, removal, ids) =>
    change({
      collection_ids: ids,
      operation: asset === "art" ? "remove_artwork" : "remove_themes",
      removal,
    })}
/>

<PopupSection
  label="Collection operations"
  description="For the collections the filters, search and open group match."
>
  <FieldRow label="Operation" for="{id}-operation">
    <Select
      id="{id}-operation"
      disabled={busy || !ready || matched.length === 0}
      options={collectionOperations}
      bind:value={collectionOperation}
    />
  </FieldRow>
  {#if collectionOperation === "set_group" || collectionOperation === "adopt"}
    <FieldRow label="Target group" for="{id}-group">
      <ValueCombobox
        id="{id}-group"
        maxlength={TEXT_LIMITS.groupName}
        placeholder="e.g. Franchises"
        options={targetGroups}
        bind:value={targetGroup}
      />
    </FieldRow>
    <DataStatus
      label="collection groups"
      error={groupsQuery.error}
      loading={groupsQuery.isFetching}
      hasData={groupsQuery.data !== undefined}
      onretry={async () => groupsQuery.refetch()}
    />
  {:else if collectionOperation === "orphan"}
    <p class="hint">
      Overture forgets their criteria, group and schedule and lists them under Unmanaged; the media
      server keeps them as they are.
    </p>
  {:else if collectionOperation === "apply_sort_title_format"}
    <FieldRow
      label="Sort title template"
      for="{id}-template"
      hint="Use &lbrace;title&rbrace; and &lbrace;group&rbrace;."
    >
      <input
        id="{id}-template"
        maxlength={TEXT_LIMITS.sortTitleFormat}
        bind:value={template}
        disabled={busy}
      />
    </FieldRow>
  {:else if collectionOperation === "set_order"}
    <FieldRow
      label="Sort"
      for="{id}-order"
      hint={capabilities.data?.smart ? "Smart collections cannot use a custom order." : undefined}
    >
      <Select id="{id}-order" disabled={busy} options={orderOptions} bind:value={order} />
    </FieldRow>
  {:else if collectionOperation === "set_visibility"}
    <FieldRow label="Visibility" for="{id}-visibility">
      <Select
        id="{id}-visibility"
        disabled={busy}
        options={VISIBILITY_OPTIONS}
        bind:value={visibility}
      />
    </FieldRow>
    <FieldRow label="Visible on home" for="{id}-home">
      <input id="{id}-home" type="checkbox" bind:checked={home} disabled={busy} />
    </FieldRow>
  {/if}
  <button
    type="button"
    class={[
      "btn btn-sm self-end",
      collectionOperation === "delete" ? "btn-danger" : "btn-secondary",
    ]}
    disabled={busy || !ready || operationTargets.length === 0 || needsGroup}
    onclick={async () => runOperation()}
  >
    Apply to {countOf(operationTargets.length, "collection")}
  </button>
</PopupSection>
