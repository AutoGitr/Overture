<script lang="ts">
  import { createQueries, createQuery } from "@tanstack/svelte-query";
  import { SvelteSet } from "svelte/reactivity";
  import {
    getArtSetOptions,
    getCollectionArtSetOptions,
    listArtSetsOptions,
    listCollectionArtSetsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    ArtCandidate,
    ArtSetPiece,
    ArtSetSlot,
    ArtSetSummary,
  } from "../../../generated/rest/types.gen";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { ART_TYPES } from "../../utils/artTypes";
  import { aspectOf, layOutSets, SET_GAP } from "../../utils/artwork/setLayout";
  import { isOneOf } from "../../utils/guards";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { countOf } from "../../utils/plural";
  import { present } from "../../utils/present";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import { flag, listOf } from "../../utils/storage";
  import CheckboxList from "../ui/CheckboxList.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import GridHeading from "../ui/GridHeading.svelte";
  import ArtSet, { type ShownArtSet } from "./ArtSet.svelte";

  /** Every Mediux Set of a title or collection, to compare and apply. */
  let {
    owner,
    open,
  }: {
    /** The title or the collection whose Sets are shown. */
    owner: { kind: "item" | "collection"; id: number };
    /** The slot open for a choice, and how one is saved in it. */
    open: { slot: ArtSetSlot; save: (art: ArtCandidate) => Promise<boolean> };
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
  // Storing a movie Overture does not have takes its details from TMDB.
  let offersOutside = $derived(
    settingsState.current.tmdb_configured && sets.some((row) => row.kind === "collection"),
  );

  // A Set's number repeats between those made for shows, movies and collections.
  const keyOf = (row: ArtSetSummary) => `${row.kind}-${row.set_id}`;
  // A title can have dozens of Sets, so each is read as it nears the view.
  const near = new SvelteSet<string>();
  const itemSetQueries = createQueries(() => ({
    queries: (forItem ? sets : []).map((row) => ({
      ...getArtSetOptions({ path: { item_id: owner.id, kind: row.kind, set_id: row.set_id } }),
      enabled: near.has(keyOf(row)),
    })),
  }));
  const collectionSetQueries = createQueries(() => ({
    queries: (forItem ? [] : sets).map((row) => ({
      ...getCollectionArtSetOptions({ path: { collection_id: owner.id, set_id: row.set_id } }),
      enabled: near.has(keyOf(row)),
    })),
  }));
  let setQueries = $derived(forItem ? itemSetQueries : collectionSetQueries);

  /** The art of what is open comes first, to compare it between Sets. */
  const rank = ({ slot }: ArtSetPiece) =>
    slot.item_id === open.slot.item_id && slot.collection_id === open.slot.collection_id ? 0 : 1;
  let shown = $derived(
    sets.map((row, index): ShownArtSet => {
      const query = present(setQueries[index], "The Set's query");
      const wanted = (query.data?.pieces ?? []).filter(({ slot }) =>
        config.artTypes.includes(slot.art_type),
      );
      const pieces = wanted
        .filter((piece) => piece.in_library || (offersOutside && config.outsideLibrary))
        .toSorted((a, b) => rank(a) - rank(b));
      const absent = wanted.length - pieces.length + (query.data?.absent ?? 0);
      return { key: keyOf(row), row, query, pieces, absent };
    }),
  );
  let filled = $derived(shown.filter(({ query, pieces }) => !query.data || pieces.length > 0));
  let hidden = $derived(shown.length - filled.length);

  let box = $state<DOMRectReadOnly>();
  // Until it is read, a Set holds the place of a poster and its background.
  const UNREAD = [2 / 3, 16 / 9];
  let placed = $derived(
    layOutSets(
      filled.map((set) => ({
        set,
        aspects: set.query.data ? set.pieces.map(aspectOf) : UNREAD,
      })),
      // Measured as soon as it is shown.
      box?.width ?? 1000,
    ),
  );
</script>

{#if setsQuery.data?.sets.length !== 0}
  <div class="art-sets">
    <GridHeading title="Mediux Sets" count={setsQuery.data?.sets.length} />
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
        {#if offersOutside}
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
        A Set is one creator's matching art. Click an image to leave it out, then apply the rest.
      </p>
      <div class="sets" style:gap="{SET_GAP}px" bind:contentRect={box}>
        {#each placed as place (place.set.key)}
          <ArtSet {owner} {open} placed={place} onnear={() => near.add(place.set.key)} />
        {/each}
      </div>
      {#if hidden > 0}
        <p class="text-muted">
          {countOf(hidden, "more Set")} with nothing to show. The ticks above, or your artwork settings,
          may leave out their images.
        </p>
      {/if}
    {/if}
  </div>
{/if}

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

  .sets {
    display: flex;
    flex-wrap: wrap;
  }
</style>
