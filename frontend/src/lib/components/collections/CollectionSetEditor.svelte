<script lang="ts">
  import { inPlace, type InPlace } from "../../utils/draft.svelte";
  import { MEDIA_TYPE_PLURALS, TEXT_LIMITS } from "../../../generated/settings";
  import { countOf } from "../../utils/plural";
  import { createMutation } from "@tanstack/svelte-query";
  import { previewCollectionSetMutation } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CollectionCapabilities,
    CollectionFieldRead,
    LibrarySectionRead,
    MediaType,
  } from "../../../generated/rest/types.gen";
  import {
    customValue,
    type SetGenerator,
  } from "../../features/collections/collectionFormShared.svelte";
  import { emptyGroup, splitList } from "../../utils/collections/collectionCriteria";
  import { errorMessage } from "../../utils/errors";
  import { inLibraryOrder, libraryScope } from "../../features/libraries.svelte";
  import CriteriaEditor from "./CriteriaEditor.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import LibraryName from "./LibraryName.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import CollectionKindField from "./CollectionKindField.svelte";

  let {
    generator: edited,
    libraryIds,
    libraries,
    capabilities,
    capabilitiesFor,
    mediaTypes,
    group,
    minimum,
    onkindchange,
  }: {
    generator: InPlace<SetGenerator>;
    /** The libraries the set creates its collections in. */
    libraryIds: string[];
    libraries: LibrarySectionRead[];
    /** What every one of the set's libraries can do. */
    capabilities: CollectionCapabilities | undefined;
    /** What a media type's libraries can do, for a custom value's criteria. */
    capabilitiesFor: (mediaType: MediaType) => CollectionCapabilities | undefined;
    /** The media types the set's libraries hold. */
    mediaTypes: MediaType[];
    /** The group the set saves into, whose collections the preview matches. */
    group: string;
    minimum: number | null;
    /** Make the set's collections smart or regular, as its group's form does. */
    onkindchange: (smart: boolean) => void;
  } = $props();
  let generator = $derived(edited.current);

  const id = $props.id();
  const preview = createMutation(() => previewCollectionSetMutation());
  let custom = $derived(generator.dimension === "custom");
  let libraryId = $derived(inLibraryOrder(libraries, libraryIds, (each) => each)[0] ?? "");
  let scope = $derived.by(() => {
    const library = libraries.find((each) => each.id === libraryId);
    return library ? libraryScope(library) : "these libraries";
  });
  /** Criteria suggest values from the first library; only shared fields are on offer. */
  let mediaType = $derived(
    libraries.find((library) => library.id === libraryId)?.media_type ?? "movie",
  );
  // Overture counts values itself, then Plex may evaluate smart collections.
  function offered(fields: CollectionFieldRead[]) {
    return fields.filter((field) => field.local && (!generator.smart || field.smart));
  }
  let fields = $derived(offered(capabilities?.fields ?? []));
  /** Each media type's first library, whose values a custom value's criteria suggest. */
  function firstLibrary(type: MediaType) {
    return inLibraryOrder(
      libraries.filter((library) => library.media_type === type),
      libraryIds,
      (each) => each,
    )[0];
  }
  let sharedSources = $derived(capabilities?.sources ?? []);
  /** What the preview is asked for: the set as the form holds it now. */
  let request = $derived({
    generator: { ...$state.snapshot(generator), library_ids: libraryIds },
    group: group.trim() || null,
    minimum_items: minimum,
  });
  /** The last preview answers the set as it is, not as it was before an edit. */
  let previewed = $derived(JSON.stringify(preview.variables?.body) === JSON.stringify(request));
  let entries = $derived(previewed ? (preview.data ?? null) : null);

  function runPreview() {
    preview.mutate({ body: request });
  }
</script>

{#if !custom}
  <FieldRow
    label="Most common only"
    for="{id}-top"
    hint="Keep the values with the most titles, such as the top 25 directors."
  >
    <input
      id="{id}-top"
      type="number"
      min="1"
      max="500"
      placeholder="Every value"
      value={generator.top ?? ""}
      oninput={(event) =>
        (generator.top = event.currentTarget.value ? event.currentTarget.valueAsNumber : null)}
    />
  </FieldRow>
  <FieldRow
    label="Only these values"
    for="{id}-include"
    hint="Values or titles, separated by commas."
  >
    <input
      id="{id}-include"
      placeholder="All values"
      value={generator.include.join(", ")}
      onchange={(event) => (generator.include = splitList(event.currentTarget.value))}
    />
  </FieldRow>
  <FieldRow label="Skip these values" for="{id}-exclude">
    <input
      id="{id}-exclude"
      placeholder="None"
      value={generator.exclude.join(", ")}
      onchange={(event) => (generator.exclude = splitList(event.currentTarget.value))}
    />
  </FieldRow>
  <FieldRow
    label="Remove from names"
    for="{id}-prefix"
    hint="For example, The Matrix Collection becomes Matrix."
  >
    <input
      id="{id}-prefix"
      maxlength={TEXT_LIMITS.setAffix}
      placeholder="Leading text, e.g. The"
      bind:value={generator.strip_prefix}
    />
    <input
      aria-label="Trailing text to remove"
      maxlength={TEXT_LIMITS.setAffix}
      placeholder="Trailing text, e.g. Collection"
      bind:value={generator.strip_suffix}
    />
  </FieldRow>
{/if}

{#if capabilities?.smart}
  <CollectionKindField
    bind:smart={() => generator.smart, onkindchange}
    mixedServers={capabilities.server_types.some((server) => server !== "plex")}
  />
{/if}

{#if custom}
  <div class="custom-values">
    <span class="form-label">Collections</span>
    {#each generator.custom_values as value, index (value)}
      <fieldset class="custom-value">
        <legend class="sr-only">Collection {index + 1}</legend>
        <div class="custom-head">
          <input
            aria-label="Collection {index + 1} name"
            maxlength={TEXT_LIMITS.setValueName}
            placeholder="Name, such as A"
            bind:value={value.name}
          />
          <button
            type="button"
            class="btn btn-ghost btn-sm"
            onclick={() =>
              (generator.custom_values = generator.custom_values.filter(
                (_, other) => other !== index,
              ))}>Remove</button
          >
        </div>
        {#each mediaTypes as type (type)}
          {const titles = $derived(MEDIA_TYPE_PLURALS[type])}
          {const typeOptions = $derived(capabilitiesFor(type))}
          {const criteria = $derived(value.criteria[type])}
          {const library = $derived(libraries.find((each) => each.id === firstLibrary(type)))}
          <label class="checkbox-group">
            <input
              type="checkbox"
              checked={criteria !== undefined}
              onchange={(event) => {
                if (event.currentTarget.checked) value.criteria[type] = emptyGroup();
                else if (type === "movie") delete value.criteria.movie;
                else delete value.criteria.show;
              }}
            />
            Makes a collection of {titles}
          </label>
          {#if criteria}
            <CriteriaEditor
              group={inPlace(() => criteria)}
              fields={offered(typeOptions?.fields ?? [])}
              sources={typeOptions?.sources ?? []}
              mediaType={type}
              libraryId={library?.id ?? null}
              scope={library ? libraryScope(library) : "these libraries"}
              label="Collection {index + 1} criteria for {titles}"
            />
          {/if}
        {/each}
      </fieldset>
    {/each}
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      onclick={() =>
        (generator.custom_values = [...generator.custom_values, customValue(mediaTypes)])}
      >Add collection</button
    >
  </div>
{:else}
  <div class="aliases">
    <span class="form-label">Rename or merge values</span>
    {#each generator.aliases as alias, index (alias)}
      <div class="pair">
        <input
          aria-label="Alias {index + 1} values"
          placeholder="Values, such as Sci-Fi, Science Fiction"
          value={alias.values.join(", ")}
          onchange={(event) => (alias.values = splitList(event.currentTarget.value))}
        />
        <input
          aria-label="Alias {index + 1} title"
          maxlength={TEXT_LIMITS.setAliasName}
          placeholder="Collection title"
          bind:value={alias.name}
        />
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          onclick={() =>
            (generator.aliases = generator.aliases.filter((_, other) => other !== index))}
          >Remove</button
        >
      </div>
    {/each}
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      onclick={() => (generator.aliases = [...generator.aliases, { values: [], name: "" }])}
      >Add alias</button
    >
    <span class="hint">One value renames its collection; several make one collection.</span>
  </div>
{/if}
<div>
  <CriteriaEditor
    group={inPlace(() => generator.criteria)}
    {fields}
    sources={sharedSources}
    {mediaType}
    {libraryId}
    {scope}
    label="Every collection also needs"
  />
</div>
<div class="preview">
  <div class="actions-row">
    <PendingButton
      type="button"
      class="btn btn-secondary"
      pending={preview.isPending}
      pendingLabel="Previewing..."
      disabled={libraryIds.length === 0}
      onclick={runPreview}>Preview collections</PendingButton
    >
  </div>
  {#if previewed && preview.error}
    <p role="alert">{errorMessage(preview.error, "Could not preview the set")}</p>
  {:else if entries}
    {const taken = $derived(entries.filter((entry) => !!entry.title_taken_by))}
    {const created = $derived(
      entries.filter((entry) => !entry.below_minimum && !entry.title_taken_by),
    )}
    <p class="hint">
      {countOf(created.length, "collection")}, {entries.filter((entry) => entry.below_minimum)
        .length} below the minimum.
    </p>
    {#if taken.length > 0}
      <p class="hint" role="alert">
        {taken.length === 1
          ? `Another collection is already titled "${taken[0]?.title}", so the set skips it.`
          : `${taken.length} titles are already taken by other collections, so the set skips them.`}
        Rename the other collection, or change the title template or aliases.
      </p>
    {/if}
    <ul class="entries">
      {#each entries as entry (`${entry.library_id}:${entry.value}`)}
        {const library = $derived(libraries.find((each) => each.id === entry.library_id))}
        <li class={{ skipped: entry.below_minimum || !!entry.title_taken_by }}>
          <span class="entry-title"
            >{entry.title}{#if libraryIds.length > 1}
              {#if library}<LibraryName {library} />{:else}({entry.library_id}){/if}
            {/if}</span
          >
          <span class="hint"
            >{countOf(entry.member_count, "title")}{entry.title_taken_by
              ? ", title taken"
              : entry.below_minimum
                ? ", below minimum"
                : entry.collection_id
                  ? ", exists"
                  : ", new"}</span
          >
        </li>
      {/each}
    </ul>
  {/if}
</div>

<style>
  .pair,
  .custom-head {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .pair input,
  .custom-head input {
    flex: 1 1 8rem;
    min-width: 0;
  }

  .custom-values,
  .aliases {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-2);
  }

  .custom-value {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    width: 100%;
    min-width: 0;
    margin: 0;
    padding: var(--space-3);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
  }

  .aliases .pair {
    width: 100%;
  }

  .preview {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-2);
  }

  .entries {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 220px), 1fr));
    gap: var(--space-1) var(--space-4);
    width: 100%;
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .entries li {
    display: flex;
    justify-content: space-between;
    gap: var(--space-2);
    font-size: var(--text-sm);
  }

  .skipped {
    opacity: 0.55;
  }
</style>
