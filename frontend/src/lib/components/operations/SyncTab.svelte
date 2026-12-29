<script lang="ts">
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import type {
    IncrementalThemeOrder,
    ServerLibraryRead,
    SyncScheduleConfigInput,
    SyncScheduleConfigOutput,
    SyncScheduleMode,
  } from "../../../generated/rest/types.gen";
  import CardColumn from "../ui/CardColumn.svelte";
  import JobPanel from "./JobPanel.svelte";
  import JobFooter from "./JobFooter.svelte";
  import CollectionChecklist from "./CollectionChecklist.svelte";
  import LibraryOptions from "../ui/LibraryOptions.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import Schedules from "../schedules/Schedules.svelte";
  import Select from "../ui/Select.svelte";
  import { fromLabels } from "../../utils/selectOptions";
  import {
    getCatalogStatusOptions,
    listServerLibrariesOptions,
    runSyncMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { syncState } from "../../stores/jobStates.svelte";
  import { syncSelection } from "../../stores/syncSelection.svelte";
  import { collectionSummary } from "../../features/operations/assetsPopup";
  import { librarySummary } from "../../features/libraries.svelte";
  import {
    choosableCollections,
    collectionGroupNames,
  } from "../../features/collectionGroups.svelte";
  import { errorMessage } from "../../utils/errors";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { formatInstant } from "../../utils/popupFormat";
  import {
    availableChoice,
    chosenCollections,
    chosenTitles,
    choosesCollections,
    filterAvailableValues,
  } from "../../utils/popupSelection";
  import {
    POLLING_CRON_PRESETS,
    ROUTINE_CRON_PRESETS,
    type CronPreset,
  } from "../../utils/operations/cronPresets";
  import { ScheduleController } from "../../features/operations/schedules.svelte";
  import CheckRow from "../ui/CheckRow.svelte";

  let {
    isActive = false,
    onfooterchange,
  }: {
    isActive?: boolean;
    onfooterchange?: (footer: Snippet) => void;
  } = $props();

  const CRON_PRESETS: Record<SyncScheduleMode, readonly CronPreset[]> = {
    full: ROUTINE_CRON_PRESETS,
    incremental: POLLING_CRON_PRESETS,
  };
  const MODE_LABELS: Record<SyncScheduleMode, string> = {
    full: "Full sync",
    incremental: "New-media polling",
  };
  const THEME_ORDER_LABELS: Record<IncrementalThemeOrder, string> = {
    off: "Disabled",
    overturedb_themerrdb: "OvertureDB -> ThemerrDB",
    themerrdb_overturedb: "ThemerrDB -> OvertureDB",
  };
  const MODE_OPTIONS = fromLabels(MODE_LABELS);
  const THEME_ORDER_OPTIONS = fromLabels(THEME_ORDER_LABELS);

  const scheduleTypeId = $props.id();

  const librariesQuery = createQuery(() => ({
    ...listServerLibrariesOptions(),
    enabled: isActive,
  }));
  const catalogStatusQuery = createQuery(() => ({
    ...getCatalogStatusOptions(),
    enabled: isActive,
  }));
  syncSelection.restore();
  let libraries: ServerLibraryRead[] = $derived(librariesQuery.data ?? []);
  let libraryKeys = $derived(libraries.map((library) => library.key));
  let selectedLibraryIds = $derived(
    filterAvailableValues(syncSelection.libraries ?? libraryKeys, libraryKeys),
  );
  /** Results show exactly while a run exists, never ahead of the server's answer. */
  const run = new OperationRun("sync", {
    blocker() {
      if (librariesQuery.isPending) return "Loading the libraries...";
      if (librariesQuery.error) return "The libraries could not be loaded";
      return hasSelectedLibraries ||
        collectionsChosen ||
        (libraries.length === 0 && settingsState.current.tmdb_configured)
        ? null
        : "Choose a library or collections";
    },
    async start() {
      saveSelection();
      await runSyncRequest.mutateAsync({
        body: { library_ids: selectedLibraryIds, ...collectionScope() },
      });
      syncState.markStartAccepted();
    },
  });
  let catalogEnabled = $derived(!!catalogStatusQuery.data?.enabled);
  let catalogStatusError = $derived(
    catalogStatusQuery.error
      ? errorMessage(catalogStatusQuery.error, "Failed to load OvertureDB status")
      : "",
  );
  const collectionGroups = collectionGroupNames(() => isActive);
  const collections = choosableCollections(() => isActive);
  /** The saved collection choice, less what no longer exists. */
  let collectionChoice = $derived(
    availableChoice(syncSelection.collections, collectionGroups(), collections()),
  );

  let scheduleMode = $state<SyncScheduleMode>("full");
  let downloadOvertureDbArt = $state(false);
  let downloadThemes = $state<IncrementalThemeOrder>("off");

  const runSyncRequest = createMutation(() => runSyncMutation());
  let checklistLibraries = $derived(libraries.map((library) => ({ ...library, id: library.key })));
  let hasSelectedLibraries = $derived(librariesQuery.isSuccess && selectedLibraryIds.length > 0);
  /** Collections chosen for a full sync, which alone can make a run. */
  let collectionsChosen = $derived(choosesCollections(collectionChoice));
  const schedules = new ScheduleController({
    kind: "sync",
    isActive: () => isActive,
    cronExpression: "0 * * * *",
    blocker() {
      if (hasSelectedLibraries) return null;
      if (scheduleMode === "incremental") return "Choose a library";
      return collectionsChosen ? null : "Choose a library or collections";
    },
    settings() {
      saveSelection();
      return { kind: "sync", config: scheduleConfig() };
    },
    load: ({ config }) => loadConfig(config),
  });

  function saveSelection() {
    syncSelection.save(selectedLibraryIds);
  }

  /**
   * Every collection, or only the chosen groups and collections; none skips
   * collections. Collections without a library sync alone, from what earlier
   * syncs stored.
   */
  function collectionScope() {
    return {
      include_collections: collectionChoice.all,
      ...chosenCollections(collectionChoice),
      items: hasSelectedLibraries || !collectionsChosen,
    };
  }

  function scheduleConfig(): SyncScheduleConfigInput {
    const incremental = scheduleMode === "incremental";
    return {
      mode: scheduleMode,
      // Polling only adds items, so it leaves collections alone.
      ...(scheduleMode === "full"
        ? collectionScope()
        : { include_collections: collectionChoice.all }),
      // Every library is saved as none named, so libraries added later sync too.
      library_ids: selectedLibraryIds.length === libraryKeys.length ? [] : selectedLibraryIds,
      download_overturedb_art: incremental && downloadOvertureDbArt,
      download_themes: incremental ? downloadThemes : "off",
    };
  }

  /** Load a schedule's saved choices into the form. */
  function loadConfig(saved: SyncScheduleConfigOutput) {
    scheduleMode = saved.mode;
    syncSelection.collections = {
      all: saved.include_collections,
      groups: saved.collection_groups ?? [],
      ids: saved.collection_ids ?? [],
    };
    downloadOvertureDbArt = saved.download_overturedb_art;
    downloadThemes = saved.download_themes;
    // A schedule without libraries syncs all of them, unless it syncs only collections.
    syncSelection.libraries = saved.items
      ? saved.library_ids.length > 0
        ? saved.library_ids
        : null
      : [];
  }

  onMount(() => {
    onfooterchange?.(syncFooter);
  });
</script>

{#if !run.hasResults}
  <CardColumn>
    <div class="option-card">
      <LibraryOptions
        libraries={checklistLibraries}
        selected={selectedLibraryIds}
        onchange={(keys) => {
          syncSelection.libraries = keys;
        }}
        query={librariesQuery}
        emptyMessage="No libraries found on media server."
      />
      {#if scheduleMode === "full"}
        <CollectionChecklist
          groups={collectionGroups()}
          collections={collections()}
          choice={collectionChoice}
          onchange={(choice) => (syncSelection.collections = choice)}
        />
      {/if}
    </div>

    <Schedules
      controller={schedules}
      emptyMessage="No saved sync schedules."
      namePlaceholder="Hourly sync"
      presets={CRON_PRESETS[scheduleMode]}
    >
      {#snippet settings()}
        <div class="schedule-config">
          <FieldRow
            label="Schedule type"
            for={scheduleTypeId}
            hint={scheduleMode === "incremental"
              ? "Adds new items only; Run now always syncs fully."
              : undefined}
          >
            <Select id={scheduleTypeId} options={MODE_OPTIONS} bind:value={scheduleMode} />
          </FieldRow>
          {#if scheduleMode === "incremental"}
            <CheckRow
              label="Download OvertureDB art for new media"
              bind:checked={downloadOvertureDbArt}
              disabled={!catalogEnabled}
            />
            <FieldRow label="Download themes for new media" for="{scheduleTypeId}-themes">
              <Select
                id="{scheduleTypeId}-themes"
                compact
                disabled={!catalogEnabled}
                options={THEME_ORDER_OPTIONS}
                bind:value={downloadThemes}
              />
            </FieldRow>
            {#if !catalogEnabled && !catalogStatusError}
              <p class="hint">Enable OvertureDB to use these.</p>
            {/if}
          {/if}
          {#if catalogStatusError}
            <div class="heading-row">
              <span class="option-error">{catalogStatusError}</span>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                onclick={async () => catalogStatusQuery.refetch()}
              >
                Retry
              </button>
            </div>
          {/if}
        </div>
      {/snippet}
      {#snippet badges(schedule)}
        <span class="badge" data-tone="muted">{MODE_LABELS[schedule.config.mode]}</span>
      {/snippet}
      {#snippet details(schedule)}
        <div>
          Libraries: {schedule.config.items
            ? schedule.config.library_ids.length > 0
              ? librarySummary(schedule.config.library_ids, checklistLibraries)
              : "All libraries"
            : "None"}
        </div>
        {#if schedule.config.mode === "full"}
          <div>
            Collections: {collectionSummary(
              schedule.config.include_collections,
              schedule.config.collection_groups,
              chosenTitles(schedule.config.collection_ids, collections()),
            )}
          </div>
        {/if}
        {#if schedule.config.mode === "incremental"}
          <div>
            Download OvertureDB art: {schedule.config.download_overturedb_art ? "Yes" : "No"}
          </div>
          <div>Download themes: {THEME_ORDER_LABELS[schedule.config.download_themes]}</div>
          {#each Object.entries(schedule.state.checkpoints) as [serverId, checkpoint] (serverId)}
            <div>
              Checkpoint{settingsState.multipleServers
                ? ` (${settingsState.server(Number(serverId))?.title ?? "removed server"})`
                : ""}: {formatInstant(checkpoint)}
            </div>
          {/each}
        {/if}
      {/snippet}
    </Schedules>
  </CardColumn>
{:else}
  <JobPanel
    job={syncState}
    unit="items"
    stats={[
      { label: "added", value: syncState.count("Added"), title: "New library items", tone: "info" },
      {
        label: "updated",
        value: syncState.count("Updated"),
        title: "Items whose metadata, art, files or seasons changed",
        tone: "accent",
      },
      { label: "unchanged", value: syncState.count("Unchanged") },
      {
        label: "removed",
        value: syncState.count("Removed"),
        title: "No longer on the server; hidden, files kept",
      },
      { label: "errors", value: syncState.count("Error"), tone: "danger" },
    ]}
  />
{/if}

{#snippet syncFooter()}
  <JobFooter {run} {schedules} />
{/snippet}

<style>
  .schedule-config {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
</style>
