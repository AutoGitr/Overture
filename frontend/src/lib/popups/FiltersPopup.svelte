<script lang="ts">
  import { AssetRemover } from "../features/assetRemoval";
  import { ListFilter } from "../features/sidebar/listFilter.svelte";
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import {
    bulkOperateCollectionsMutation,
    getLibrariesOptions,
    listCatalogEntriesOptions,
    listCollectionsOptions,
    removeItemsMutation,
    setItemsMonitoredMutation,
  } from "../../generated/rest/@tanstack/svelte-query.gen";
  import { uiState } from "../stores/uiState.svelte";
  import { errorMessage } from "../utils/errors";
  import { filterAvailableValues } from "../utils/popupSelection";
  import {
    ART_SLOT_LABELS,
    ART_SOURCES,
    CHOICE_FILTERS,
    FILTER_GROUPS,
    THEME_SOURCES,
    VALUE_FILTERS,
    metadataIssuesFor,
    filterSections,
    shownValues,
    type ChoiceFilter,
    type FilterState,
    type ValueFilter,
  } from "../utils/sidebar/sidebarFilters";
  import {
    METADATA_ISSUES,
    SELECTED_ART_SOURCE_LABELS,
    THEME_ID_SOURCE_LABELS,
  } from "../../generated/settings";
  import BulkCollectionOperations from "../components/filters/BulkCollectionOperations.svelte";
  import BulkItemOperations from "../components/filters/BulkItemOperations.svelte";
  import CardColumn from "../components/ui/CardColumn.svelte";
  import CatalogDraftsCard from "../components/catalog/CatalogDraftsCard.svelte";
  import CustomFilterCard from "../components/filters/CustomFilterCard.svelte";
  import Checklist from "../components/ui/Checklist.svelte";
  import LibraryOptions from "../components/ui/LibraryOptions.svelte";
  import FieldRow from "../components/ui/FieldRow.svelte";
  import PopupSection from "../components/ui/PopupSection.svelte";
  import PopupShell from "../components/ui/PopupShell.svelte";
  import RangeFields from "../components/ui/RangeFields.svelte";
  import SegmentedControl from "../components/ui/SegmentedControl.svelte";
  import Select from "../components/ui/Select.svelte";
  import type { SelectOption } from "../utils/selectOptions";
  import { SectionView, setSectionView } from "../stores/sectionState.svelte";
  import { settingsState } from "../stores/settingsState.svelte";
  import { alphabetical } from "../utils/sidebar/alphabetical";
  import { keysOf } from "../utils/records";
  import { COLLECTION_POSTER_OPTIONS } from "../utils/collections/collectionPosters";
  import { filterState, defaultFilters } from "../stores/filterState.svelte";

  // Its sections stay as the user left them across visits and reloads.
  setSectionView(new SectionView(() => true, "filters"));
  const id = $props.id();

  let draft = $state<FilterState>($state.snapshot(filterState.current));

  /** The art the art filters can look at: season posters only a show's. */
  let artFilterSlots = $derived([
    ["any", "Any art"] as const,
    ...keysOf(ART_SLOT_LABELS)
      .filter((slot) => slot !== "season_posters" || uiState.sidebarTab === "show")
      .map((slot) => [slot, ART_SLOT_LABELS[slot]] as const),
  ]);
  const MATCH_MODE_OPTIONS = [
    ["any", "Any selected"],
    ["all", "All selected"],
  ] as const;

  const librariesQuery = createQuery(() => ({
    ...getLibrariesOptions(
      uiState.sidebarMode === "collections" ? {} : { query: { media_type: uiState.sidebarTab } },
    ),
    enabled: uiState.sidebarSource === "library",
  }));
  let libraries = $derived(librariesQuery.data ?? []);
  const collectionsQuery = createQuery(() => ({
    ...listCollectionsOptions(),
    enabled:
      uiState.sidebarSource === "library" &&
      uiState.sidebarMode === "items" &&
      settingsState.hasServers,
  }));
  let collections = $derived(
    alphabetical(
      (collectionsQuery.data ?? []).filter((row) => row.media_types.includes(uiState.sidebarTab)),
      (row) => row.title,
    ),
  );
  let collectionOptions = $derived<SelectOption<number | null>[]>([
    { value: null, label: "Any collection" },
    ...collections.map((row) => ({ value: row.id, label: row.title })),
  ]);
  let filters = $derived<FilterState>({
    ...draft,
    libraryIds: librariesQuery.isSuccess
      ? filterAvailableValues(
          draft.libraryIds,
          libraries.map((library) => library.id),
        )
      : draft.libraryIds,
    collectionId:
      collectionsQuery.isSuccess && collections.every((row) => row.id !== draft.collectionId)
        ? null
        : draft.collectionId,
  });

  const bulkCollectionsRequest = createMutation(() => bulkOperateCollectionsMutation());
  const monitorItemsRequest = createMutation(() => setItemsMonitoredMutation());
  const removeItemsRequest = createMutation(() => removeItemsMutation());

  const remover = new AssetRemover();
  let bulkActionBusy = $derived(
    monitorItemsRequest.isPending ||
      removeItemsRequest.isPending ||
      bulkCollectionsRequest.isPending ||
      !!remover.removing,
  );

  let catalogPosters = $state(uiState.catalogPosters);
  const catalogQuery = createQuery(() => ({
    ...listCatalogEntriesOptions({
      query:
        uiState.sidebarMode === "collections"
          ? { media_type: "collection", posters: catalogPosters }
          : { media_type: uiState.sidebarTab },
    }),
    enabled: uiState.sidebarSource === "overturedb",
  }));
  const filter = new ListFilter(() => filters);
  let metadataIssueOptions = $derived(metadataIssuesFor(filter.context));
  let values = $derived(shownValues(filter.context));

  /** Nothing differs from the filters in use, so Apply would change nothing. */
  let unchanged = $derived(
    JSON.stringify(filters) === JSON.stringify(filterState.current) &&
      catalogPosters === uiState.catalogPosters,
  );

  function apply() {
    filterState.set($state.snapshot(filters));
    uiState.setCatalogPosters(catalogPosters);
    uiState.closePopup();
  }

  function clear() {
    draft = defaultFilters();
  }
</script>

{#snippet value(key: ValueFilter)}
  {const label = $derived(VALUE_FILTERS[key].label)}
  {#if key === "resolution"}
    <FieldRow {label}>
      <SegmentedControl
        label="Resolution art type"
        options={artFilterSlots}
        bind:value={draft.resolution.artType}
      />
    </FieldRow>
    <RangeFields
      minLabel="Min width (px)"
      maxLabel="Max width (px)"
      bind:min={draft.resolution.min}
      bind:max={draft.resolution.max}
    />
    <p class="hint">Artwork without a known width is hidden while a limit is set.</p>
  {:else if key === "artSource"}
    <FieldRow {label}>
      <SegmentedControl
        label="Art source art type"
        options={artFilterSlots}
        bind:value={draft.artSource.artType}
      />
    </FieldRow>
    <Checklist
      label="Sources"
      options={ART_SOURCES.map((source) => ({
        value: source,
        label: SELECTED_ART_SOURCE_LABELS[source],
      }))}
      selected={draft.artSource.sources}
      onchange={(sources) => (draft.artSource.sources = sources)}
    />
  {:else if key === "collection"}
    <FieldRow {label} for="{id}-collection">
      <Select
        id="{id}-collection"
        options={collectionOptions}
        bind:value={() => filters.collectionId, (next) => (draft.collectionId = next)}
      />
    </FieldRow>
    {#if collectionsQuery.isError}
      <p class="hint">{errorMessage(collectionsQuery.error, "Failed to load collections")}</p>
    {/if}
  {:else if key === "themeLength"}
    <FieldRow {label} />
    <RangeFields
      minLabel="Min length (s)"
      maxLabel="Max length (s)"
      bind:min={draft.themeLength.min}
      bind:max={draft.themeLength.max}
    />
    <p class="hint">Themes without a known length are hidden while a limit is set.</p>
  {:else if key === "themeSources"}
    <Checklist
      {label}
      options={THEME_SOURCES.map((source) => ({
        value: source,
        label: THEME_ID_SOURCE_LABELS[source],
      }))}
      selected={draft.themeSources}
      onchange={(sources) => (draft.themeSources = sources)}
    />
  {:else}
    <!-- Metadata issues: libraries and the saved filter have cards of their own. -->
    <FieldRow label="Match">
      <SegmentedControl
        label="Metadata issues match mode"
        options={MATCH_MODE_OPTIONS}
        bind:value={draft.metadataIssues.mode}
      />
    </FieldRow>
    <Checklist
      label="Issues"
      options={metadataIssueOptions.map((flag) => ({
        value: flag,
        label: METADATA_ISSUES[flag].label,
      }))}
      selected={draft.metadataIssues.flags}
      onchange={(flags) => (draft.metadataIssues.flags = flags)}
    />
  {/if}
{/snippet}

{#snippet choice(key: ChoiceFilter)}
  {const { label, options } = $derived(CHOICE_FILTERS[key])}
  <FieldRow {label}>
    <SegmentedControl
      {label}
      {options}
      bind:value={() => draft[key], (chosen) => (draft[key] = chosen)}
    />
  </FieldRow>
{/snippet}

<PopupShell title="Filters & operations" size="wide" onclose={() => uiState.closePopup()}>
  <!-- Names share one column and every control fills the rest of the row,
       with its options at equal widths; where that leaves a control too
       narrow for its options, it moves under its name. -->
  <CardColumn
    --field-label-flex="0 0 clamp(7rem, 30%, 11rem)"
    --field-control-flex="1 1 0"
    --field-control-min="min(100%, 17rem)"
    --field-segmented-width="100%"
    --field-input-flex="1 1 auto"
    --segment-flex="1 1 0"
    --segmented-wrap="nowrap"
  >
    {#if values.includes("libraries") && librariesQuery.isError}
      <PopupSection label={VALUE_FILTERS.libraries.label}>
        <p class="hint">{errorMessage(librariesQuery.error, "Failed to load libraries")}</p>
      </PopupSection>
    {:else if values.includes("libraries") && libraries.length > 1}
      <PopupSection
        label={VALUE_FILTERS.libraries.label}
        description={filters.libraryIds.length === 0
          ? "All libraries"
          : `${filters.libraryIds.length} of ${libraries.length} selected`}
      >
        <LibraryOptions
          {libraries}
          selected={filters.libraryIds}
          onchange={(ids) => (draft.libraryIds = ids)}
        />
      </PopupSection>
    {/if}
    {#if values.includes("customFilter")}
      <CustomFilterCard bind:filterId={draft.customFilter} mediaType={uiState.sidebarTab} />
    {/if}
    {#each filterSections(filter.context) as { group, values: held, choices } (group)}
      <PopupSection label={FILTER_GROUPS[group]}>
        {#each held as key (key)}
          <div class="filter-run">{@render value(key)}</div>
        {/each}
        {#if choices.length > 0}
          <div class="filter-run">
            {#if group === "status" && filter.context.scope === "overturedb" && uiState.sidebarMode === "collections"}
              <FieldRow label="Poster style">
                <SegmentedControl
                  label="Poster style"
                  options={COLLECTION_POSTER_OPTIONS}
                  bind:value={catalogPosters}
                />
              </FieldRow>
            {/if}
            {#each choices as key (key)}
              {@render choice(key)}
            {/each}
          </div>
        {/if}
      </PopupSection>
    {/each}
    {#each ["collection", "metadataIssues"] as const as key (key)}
      {#if values.includes(key)}
        <PopupSection label={VALUE_FILTERS[key].label}>
          {@render value(key)}
        </PopupSection>
      {/if}
    {/each}

    {#if filter.context.scope === "library"}
      <BulkItemOperations
        {filter}
        monitoring={monitorItemsRequest}
        removal={removeItemsRequest}
        {remover}
      />
    {:else if filter.context.scope === "collections"}
      <BulkCollectionOperations {filter} request={bulkCollectionsRequest} {remover} />
    {:else if filter.context.scope === "overturedb"}
      <CatalogDraftsCard entries={filter.keep("overturedb", catalogQuery.data ?? [])} />
    {/if}
  </CardColumn>

  {#snippet footer()}
    <button
      type="button"
      class="btn btn-secondary actions-start"
      onclick={clear}
      disabled={bulkActionBusy}>Reset filters</button
    >
    <button type="button" class="btn btn-secondary" onclick={() => uiState.closePopup()}
      >Cancel</button
    >
    <button
      type="button"
      class="btn btn-primary"
      onclick={apply}
      disabled={bulkActionBusy || unchanged}
      title={unchanged ? "These are the filters in use" : undefined}>Apply filters</button
    >
  {/snippet}
</PopupShell>

<style>
  /* Filters that hold a value span rows, so a rule sets each apart. */
  .filter-run {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
  .filter-run + .filter-run {
    padding-top: var(--space-2);
    border-top: var(--border-subtle);
  }
</style>
