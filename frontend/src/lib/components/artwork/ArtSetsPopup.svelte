<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    listArtSetsOptions,
    listCollectionArtSetsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { ART_TYPES } from "../../utils/artTypes";
  import { isOneOf } from "../../utils/guards";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import { flag, listOf } from "../../utils/storage";
  import CheckboxList from "../ui/CheckboxList.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import PopupShell from "../ui/PopupShell.svelte";
  import ArtSet from "./ArtSet.svelte";

  let {
    owner,
    onclose,
  }: {
    /** The title or the collection whose Sets are shown. */
    owner: { kind: "item" | "collection"; id: number };
    onclose: () => void;
  } = $props();

  let forItem = $derived(owner.kind === "item");
  const itemSetsQuery = createQuery(() => ({
    ...listArtSetsOptions({ path: { item_id: owner.id } }),
    enabled: forItem,
  }));
  const collectionSetsQuery = createQuery(() => ({
    ...listCollectionArtSetsOptions({ path: { collection_id: owner.id } }),
    enabled: !forItem,
  }));
  let setsQuery = $derived(forItem ? itemSetsQuery : collectionSetsQuery);
  let sets = $derived(setsQuery.data?.sets ?? []);

  const config = persistedState("artSets", {
    artTypes: listOf(isOneOf(ART_TYPES), [...ART_TYPES]),
    onlyThisTitle: flag(false),
  });
  const TYPE_OPTIONS = [
    { value: "poster", label: "Posters" },
    { value: "season_poster", label: "Season posters" },
    { value: "background", label: "Backgrounds" },
  ] as const;
  // Only a show's Sets have season posters, and only a collection's other titles.
  let typeOptions = $derived(
    TYPE_OPTIONS.filter(
      ({ value }) => value !== "season_poster" || sets.some((row) => row.kind === "show"),
    ),
  );
  let coversOthers = $derived(forItem && sets.some((row) => row.kind === "collection"));
</script>

<PopupShell title="Mediux Sets" size="full" {onclose}>
  {#snippet about()}
    <p>
      A Set is one creator's matching art. Applying it selects every image you have not left out, in
      place of what is selected now, and downloads it as if you had chosen each one. Click an image
      to leave it out.
    </p>
  {/snippet}

  <DataStatus
    label="Sets"
    error={setsQuery.error}
    loading={setsQuery.isFetching}
    hasData={setsQuery.data !== undefined}
    onretry={async () => setsQuery.refetch()}
  />
  {#if setsQuery.isLoading}
    <p class="text-muted">Loading Sets...</p>
  {:else if sets.length > 0}
    <div class="toolbar" role="group" aria-label="Images to show and apply">
      <CheckboxList
        options={typeOptions}
        selected={config.artTypes}
        ontoggle={(value) => {
          config.artTypes = toggleSelectedValue(config.artTypes, value);
          config.save();
        }}
      />
      {#if coversOthers}
        <label class="checkbox-group">
          <input type="checkbox" bind:checked={config.onlyThisTitle} onchange={config.save} />
          <span>Only this title</span>
        </label>
      {/if}
    </div>
    <div class="sets">
      <!-- A Set's number repeats between those made for shows, movies and collections. -->
      {#each sets as row (`${row.kind}-${row.set_id}`)}
        <ArtSet
          {owner}
          {row}
          artTypes={config.artTypes}
          onlyItem={coversOthers && config.onlyThisTitle ? owner.id : null}
        />
      {/each}
    </div>
  {:else if setsQuery.data}
    <p class="text-muted">Mediux has no Sets for this {forItem ? "title" : "collection"}.</p>
  {/if}
</PopupShell>

<style>
  /* Stays in view while the Sets scroll under it. */
  .toolbar {
    position: sticky;
    top: 0;
    z-index: 1;
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2) var(--space-6);
    margin-inline: calc(-1 * var(--popup-pad));
    padding: var(--space-2) var(--popup-pad);
    background: var(--bg-elevated);
    border-bottom: var(--border-subtle);
  }

  /* Each Set is as wide as its images, so small ones share a row. */
  .sets {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: var(--space-4);
    padding-block: var(--space-4);
  }
</style>
