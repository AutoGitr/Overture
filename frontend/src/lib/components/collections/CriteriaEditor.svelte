<script lang="ts">
  import { inPlace, type InPlace } from "../../utils/draft.svelte";
  import ClipboardPaste from "@lucide/svelte/icons/clipboard-paste";
  import Copy from "@lucide/svelte/icons/copy";
  import CopyPlus from "@lucide/svelte/icons/copy-plus";
  import Plus from "@lucide/svelte/icons/plus";
  import X from "@lucide/svelte/icons/x";
  import { createQuery } from "@tanstack/svelte-query";
  import { listSavedFiltersOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CollectionFieldRead,
    CollectionSourceRead,
    FilterGroupOutput,
    MediaType,
  } from "../../../generated/rest/types.gen";
  import { criteriaClipboard, type Copied } from "../../stores/criteriaClipboard.svelte";
  import {
    emptyGroup,
    fieldCondition,
    groupFits,
  } from "../../utils/collections/collectionCriteria";
  import CriteriaCondition from "./CriteriaCondition.svelte";
  import CriteriaEditor from "./CriteriaEditor.svelte";
  import Select from "../ui/Select.svelte";
  import { toOptions } from "../../utils/selectOptions";

  let {
    group: edited,
    fields,
    sources,
    mediaType,
    libraryId,
    scope,
    label,
    depth = 0,
    onremove = null,
    onduplicate = null,
  }: {
    group: InPlace<FilterGroupOutput>;
    fields: CollectionFieldRead[];
    sources: CollectionSourceRead[];
    mediaType: MediaType;
    /** The library whose values are suggested; null for every library of the media type. */
    libraryId: string | null;
    /** What the criteria test, as a message names it, such as "Movies on Plex". */
    scope: string;
    /** Names the group for assistive technology, such as "Criteria". */
    label: string;
    depth?: number;
    /** A nested group's own actions; the top group has none. */
    onremove?: (() => void) | null;
    onduplicate?: (() => void) | null;
  } = $props();
  let group = $derived(edited.current);

  /** Nesting stops here, as adding a group does. */
  const MAX_DEPTH = 3;
  let copied = $derived(criteriaClipboard.copied);
  let pasteBlocker = $derived.by(() => {
    if (!criteriaClipboard.fits({ fields, sources, mediaType })) {
      return `These criteria cannot test the copied ${copied?.kind}`;
    }
    if (copied?.kind === "group" && depth >= MAX_DEPTH) return "Groups nest only this deep";
    return null;
  });

  // Saved filters join the top group only, as one of its groups.
  const saved = createQuery(() => ({ ...listSavedFiltersOptions(), enabled: depth === 0 }));
  /** The saved filters these criteria can test everything of. */
  let insertable = $derived(
    depth === 0
      ? (saved.data ?? []).filter(
          (entry) =>
            entry.media_types.includes(mediaType) &&
            groupFits(
              entry.criteria,
              { fields, sources, mediaType },
              entry.media_type ?? mediaType,
            ),
        )
      : [],
  );

  /** Each adds its filter; the list then shows its placeholder again. */
  let insertOptions = $derived(
    insertable.map(({ id, name, criteria }) => ({
      value: id,
      label: name,
      choose: () => {
        group.groups.push(structuredClone(criteria));
      },
    })),
  );
  const MODE_OPTIONS = toOptions(["all", "any"] as const);

  function paste(from: Copied) {
    if (from.kind === "condition") group.conditions.push(structuredClone(from.condition));
    else group.groups.push(structuredClone(from.group));
  }
</script>

<fieldset class={["group", { nested: depth > 0 }]}>
  <legend class="sr-only">{label}</legend>
  <div class="head">
    <span class="mode"
      >Match
      <Select compact label="{label} match" options={MODE_OPTIONS} bind:value={group.mode} />
      of the following</span
    >
    {#if onremove && onduplicate}
      <div class="head-actions">
        <button
          type="button"
          class="btn btn-ghost btn-sm btn-icon"
          aria-label="Copy {label}"
          title="Copy group, to paste into any criteria"
          onclick={() => criteriaClipboard.copyGroup(mediaType, group)}><Copy size={14} /></button
        >
        <button
          type="button"
          class="btn btn-ghost btn-sm btn-icon"
          aria-label="Duplicate {label}"
          title="Duplicate group"
          onclick={onduplicate}><CopyPlus size={14} /></button
        >
        <button
          type="button"
          class="btn btn-ghost btn-sm btn-icon"
          aria-label="Remove {label}"
          title="Remove group"
          onclick={onremove}><X size={14} /></button
        >
      </div>
    {/if}
  </div>
  {#each group.conditions as condition, index (condition)}
    <CriteriaCondition
      bind:condition={() => condition, (value) => (group.conditions[index] = value)}
      {fields}
      {sources}
      {mediaType}
      {libraryId}
      {scope}
      label="{label} condition {index + 1}"
      onduplicate={() => group.conditions.splice(index + 1, 0, $state.snapshot(condition))}
      oncopy={() => criteriaClipboard.copyCondition(mediaType, condition)}
      onremove={() => group.conditions.splice(index, 1)}
    />
  {/each}
  {#each group.groups as nested, index (nested)}
    <CriteriaEditor
      group={inPlace(() => nested)}
      {fields}
      {sources}
      {mediaType}
      {libraryId}
      {scope}
      label="{label} group {index + 1}"
      depth={depth + 1}
      onremove={() => group.groups.splice(index, 1)}
      onduplicate={() => group.groups.splice(index + 1, 0, $state.snapshot(nested))}
    />
  {/each}
  {#if group.conditions.length === 0 && group.groups.length === 0}
    <p class="hint">No conditions yet.</p>
  {/if}
  <div class="actions">
    {const [first] = $derived(fields)}
    <button
      type="button"
      class="btn btn-ghost btn-sm"
      disabled={!first}
      onclick={first &&
        (() => {
          group.conditions.push(fieldCondition(first));
        })}><Plus size={14} /> Condition</button
    >
    {#if depth < MAX_DEPTH}
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        onclick={() => {
          group.groups.push(emptyGroup(group.mode === "all" ? "any" : "all"));
        }}><Plus size={14} /> Group</button
      >
    {/if}
    {#if insertable.length > 0}
      <Select
        compact
        label="Add a saved filter to {label}"
        placeholder="Add saved filter..."
        options={insertOptions}
        value={null}
      />
    {/if}
    {#if copied}
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        aria-label="Paste copied {copied.kind} into {label}"
        disabled={!!pasteBlocker}
        title={pasteBlocker}
        onclick={() => paste(copied)}><ClipboardPaste size={14} /> Paste {copied.kind}</button
      >
    {/if}
  </div>
</fieldset>

<style>
  .group {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    min-width: 0;
    margin: 0;
    padding: var(--space-3);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
  }

  .nested {
    background: var(--bg-tertiary);
  }

  .head,
  .actions {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }

  .actions {
    flex-wrap: wrap;
    justify-content: flex-start;
  }

  .head-actions {
    display: flex;
    gap: 2px;
  }

  .mode {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
  }
</style>
