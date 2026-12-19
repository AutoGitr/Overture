<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    listArtSetsOptions,
    listCollectionArtSetsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { ART_TYPES } from "../../utils/artTypes";
  import { isOneOf } from "../../utils/guards";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import { flag, listOf } from "../../utils/storage";
  import CheckboxList from "../ui/CheckboxList.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import ArtSet from "./ArtSet.svelte";

  /** Every Mediux Set of a title or collection, to compare and apply. */
  let {
    owner,
  }: {
    /** The title or the collection whose Sets are shown. */
    owner: { kind: "item" | "collection"; id: number };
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
    outsideLibrary: flag(false),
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
  let franchise = $derived(sets.some((row) => row.kind === "collection"));
  let onlyItem = $derived(forItem && franchise && config.onlyThisTitle ? owner.id : null);
  // Storing a movie Overture does not have takes its details from TMDB.
  let offersOutside = $derived(franchise && settingsState.current.tmdb_configured);
</script>

<div class="art-sets">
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
      {#if forItem && franchise}
        <label class="checkbox-group">
          <input type="checkbox" bind:checked={config.onlyThisTitle} onchange={config.save} />
          <span>Only this title</span>
        </label>
      {/if}
      {#if offersOutside && onlyItem === null}
        <label
          class="checkbox-group"
          title="Applying adds them to Overture; their art downloads once a sync finds their folders"
        >
          <input type="checkbox" bind:checked={config.outsideLibrary} onchange={config.save} />
          <span>Movies not in your library</span>
        </label>
      {/if}
    </div>
    <p class="text-muted">
      A Set is one creator's matching art. Applying it selects the images shown; click one to leave
      it out.
    </p>
    <div class="sets">
      <!-- A Set's number repeats between those made for shows, movies and collections. -->
      {#each sets as row (`${row.kind}-${row.set_id}`)}
        <ArtSet
          {owner}
          {row}
          artTypes={config.artTypes}
          {onlyItem}
          outsideLibrary={offersOutside && config.outsideLibrary}
        />
      {/each}
    </div>
  {:else if setsQuery.data}
    <p class="text-muted">Mediux has no Sets for this {forItem ? "title" : "collection"}.</p>
  {/if}
</div>

<style>
  .art-sets {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    font-size: var(--text-sm);
  }

  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2) var(--space-5);
  }

  /* Each Set is as wide as its images, so small ones share a row. */
  .sets {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: var(--space-4);
  }
</style>
