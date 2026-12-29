<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Copy from "@lucide/svelte/icons/copy";
  import { createQuery } from "@tanstack/svelte-query";
  import { onMount } from "svelte";
  import {
    getCatalogEntryOptions,
    getCollectionRecordOptions,
    getItemRecordOptions,
  } from "../../generated/rest/@tanstack/svelte-query.gen";
  import CardColumn from "../components/ui/CardColumn.svelte";
  import DataStatus from "../components/ui/DataStatus.svelte";
  import Disclosure from "../components/ui/Disclosure.svelte";
  import PopupShell from "../components/ui/PopupShell.svelte";
  import { routedCatalogEntry, routedCollectionId, routedItemId } from "../router/routes";
  import { createNotifier } from "../stores/notificationState.svelte";
  import { SectionView } from "../stores/sectionState.svelte";
  import { uiState } from "../stores/uiState.svelte";
  import { dbRecordFields, type DisplayField } from "../utils/catalog/dbRecordFields";

  /** Its field groups, closed until opened while it is open. */
  const sections = new SectionView(() => false);
  let catalogEntry = $derived(routedCatalogEntry());
  let collectionId = $derived(catalogEntry ? null : routedCollectionId());
  let itemId = $derived(catalogEntry || collectionId !== null ? null : routedItemId());
  // Opening the popup reads the record again, so it shows what is stored as it opens.
  const itemRecord = createQuery(() => ({
    ...getItemRecordOptions({ path: { item_id: itemId ?? 0 } }),
    enabled: itemId !== null,
    refetchOnMount: "always" as const,
  }));
  const collectionRecord = createQuery(() => ({
    ...getCollectionRecordOptions({ path: { collection_id: collectionId ?? 0 } }),
    enabled: collectionId !== null,
    refetchOnMount: "always" as const,
  }));
  let recordQuery = $derived(collectionId === null ? itemRecord : collectionRecord);
  let record = $derived(catalogEntry ? null : (recordQuery.data ?? null));
  /** The record's own row, and those of the tables that belong to it. */
  let [own, ...related] = $derived(record?.stored ?? []);
  let storedTitle = $derived(own?.values.title);
  let subjectTitle = $derived(
    catalogEntry?.entry_key ?? (typeof storedTitle === "string" ? storedTitle : null),
  );
  let recordTitle = $derived(
    subjectTitle ? `Database record - ${subjectTitle}` : "Database record",
  );
  const feedback = createNotifier();
  let copiedField = $state<string | null>(null);
  // The open entry's detail, shared with its page, holds any local draft.
  const entryQuery = createQuery(() => ({
    ...getCatalogEntryOptions({
      path: catalogEntry ?? { media_type: "movie", entry_key: "" },
    }),
    enabled: catalogEntry !== null,
  }));
  let entryDetail = $derived(catalogEntry ? entryQuery.data : null);

  /** Clears the "copied" mark; a later copy restarts it. */
  let copiedTimer: ReturnType<typeof setTimeout> | undefined;

  onMount(() => () => clearTimeout(copiedTimer));

  async function copyValue(field: DisplayField) {
    feedback.clear();
    try {
      await navigator.clipboard.writeText(field.value);
      copiedField = field.key;
      clearTimeout(copiedTimer);
      copiedTimer = setTimeout(() => (copiedField = null), 1500);
    } catch {
      feedback.warning("Clipboard access is unavailable. Select and copy the value manually.");
    }
  }
</script>

{#snippet rows(key: string, title: string, fields: DisplayField[])}
  <Disclosure
    {title}
    open={sections.isOpen(key)}
    ontoggle={(open) => sections.setOpen(key, open)}
    --disclosure-title-weight="500"
    --disclosure-title-color="var(--text-secondary)"
  >
    {@render fieldTable(fields, `${key}:`)}
  </Disclosure>
{/snippet}

{#snippet fieldTable(fields: DisplayField[], scope = "")}
  <div class="db-table">
    {#each fields as field (field.key)}
      {const key = $derived(`${scope}${field.key}`)}
      <button type="button" class="db-row" onclick={async () => copyValue({ ...field, key })}>
        <span class="db-key">{field.key}</span>
        <span class="db-value truncate">{field.value}</span>
        {#if copiedField === key}
          <Check size={12} class="text-success" />
        {:else}
          <Copy size={12} class="text-tertiary" />
        {/if}
      </button>
    {/each}
  </div>
{/snippet}

<PopupShell title={recordTitle} onclose={() => uiState.closePopup()}>
  <CardColumn>
    {#if !catalogEntry}
      <DataStatus label="database record" query={recordQuery} />
    {:else}
      <DataStatus label="OvertureDB entry" query={entryQuery} />
    {/if}
    {#if record && own}
      <section class="option-card">
        <h3 class="form-label">Stored in {own.table}</h3>
        {@render fieldTable(dbRecordFields(own.values), "own:")}
        {#if Object.keys(record.values).length > 0}
          {@render rows(
            "values",
            "Values, such as genres and people",
            dbRecordFields(record.values),
          )}
        {/if}
        {#each related as row, index (row)}
          {@render rows(`related-${index}`, row.title, dbRecordFields(row.values))}
        {/each}
      </section>
      <section class="option-card">
        <h3 class="form-label">Derived by the API</h3>
        <p class="hint">
          What Overture shows that no column stores, worked out from the rows above.
        </p>
        {@render fieldTable(dbRecordFields(record.derived), "derived:")}
      </section>
    {/if}
    {#if entryDetail?.draft}
      <section class="option-card">
        <h3 class="form-label">Local draft</h3>
        {@render fieldTable(dbRecordFields(entryDetail.draft), "draft:")}
      </section>
    {/if}
    {const entry = $derived(entryDetail?.entry ?? record?.catalog)}
    {#if entry}
      <section class="option-card">
        <h3 class="form-label">OvertureDB entry</h3>
        {@render fieldTable(dbRecordFields(entry), "catalog:")}
      </section>
    {:else if record}
      <p class="hint">OvertureDB has no entry for this.</p>
    {/if}
  </CardColumn>
</PopupShell>

<style>
  .db-table {
    display: flex;
    flex-direction: column;
  }

  .db-row {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    width: 100%;
    padding: var(--space-1) 0;
    text-align: left;
    font-size: var(--text-xs);
    border-bottom: var(--border-subtle);
  }

  .db-row:last-child {
    border-bottom: none;
  }

  @media (hover: hover) {
    .db-row:hover {
      background: var(--bg-hover);
    }
  }

  .db-key {
    width: min(240px, 42%);
    flex-shrink: 0;
    font-family: var(--font-mono);
    color: var(--accent);
    overflow-wrap: anywhere;
  }

  .db-value {
    -webkit-user-select: text;
    user-select: text;
    flex: 1;
    min-width: 0;
    font-family: var(--font-mono);
    color: var(--text-secondary);
  }
</style>
