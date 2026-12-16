<script lang="ts">
  import Image from "@lucide/svelte/icons/image";
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import type {
    AssetsScheduleResponse,
    LibrarySectionRead,
  } from "../../../generated/rest/types.gen";
  import CardColumn from "../ui/CardColumn.svelte";
  import AssetsConfigurationPanel from "./AssetsConfigurationPanel.svelte";
  import AssetsResultsView from "./AssetsResultsView.svelte";
  import AssetDownloads from "./AssetDownloads.svelte";
  import AssetsSchedulePanel from "./AssetsSchedulePanel.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import ScheduleSaveButton from "../schedules/ScheduleSaveButton.svelte";
  import JobFooter from "./JobFooter.svelte";
  import {
    createAssetsScheduleMutation,
    deleteAssetsScheduleMutation,
    getLibrariesOptions,
    getCatalogStatusOptions,
    listAssetsSchedulesOptions,
    runAssetsScheduleMutation,
    startAssetsMutation,
    stopAssetsMutation,
    updateAssetsScheduleMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { assetsArtState, assetsThemesState } from "../../stores/assetsJobState.svelte";
  import {
    buildAssetsStopRequest,
    type AssetsRequest,
  } from "../../features/operations/assetsPopup";
  import { errorMessage } from "../../utils/errors";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import {
    choosableCollections,
    collectionGroupNames,
  } from "../../features/collections/collectionGroups.svelte";
  import { ScheduleController } from "../../features/operations/schedules.svelte";

  let {
    isActive = false,
    onfooterchange,
  }: {
    isActive?: boolean;
    onfooterchange?: (footer: Snippet) => void;
  } = $props();

  const movieLibrariesQuery = createQuery(() => ({
    ...getLibrariesOptions({ query: { media_type: "movie" } }),
    enabled: isActive,
  }));
  const showLibrariesQuery = createQuery(() => ({
    ...getLibrariesOptions({ query: { media_type: "show" } }),
    enabled: isActive,
  }));
  const catalogStatusQuery = createQuery(() => ({
    ...getCatalogStatusOptions(),
    enabled: isActive,
  }));
  let movieLibraries: LibrarySectionRead[] = $derived(movieLibrariesQuery.data ?? []);
  let showLibraries: LibrarySectionRead[] = $derived(showLibrariesQuery.data ?? []);
  let librariesLoaded = $derived(movieLibrariesQuery.isSuccess && showLibrariesQuery.isSuccess);
  let librariesError = $derived.by(() => {
    const error = movieLibrariesQuery.error ?? showLibrariesQuery.error;
    return error ? errorMessage(error, "Failed to load libraries") : "";
  });
  // Sources OvertureDB serves are left out while it is off, never unselected.
  let catalogEnabled = $derived(!!catalogStatusQuery.data?.enabled);
  let catalogStatusError = $derived(
    catalogStatusQuery.error
      ? errorMessage(catalogStatusQuery.error, "Failed to load OvertureDB status")
      : "",
  );
  let collectionsSupported = $derived(settingsState.current.collections_supported);
  const collectionGroups = collectionGroupNames(() => isActive && collectionsSupported);
  const form = new AssetsForm({
    movieLibraries: () => movieLibraries,
    showLibraries: () => showLibraries,
    librariesLoaded: () => librariesLoaded,
    catalogEnabled: () => catalogEnabled,
    collectionGroups,
    collections: choosableCollections(() => isActive && collectionsSupported),
  });
  const config = form.config;

  const run = new OperationRun("assets", {
    blocker: () => form.blocker,
    results: () => [
      ...(assetsArtState.hasRun ? (["assets_art"] as const) : []),
      ...(assetsThemesState.hasRun ? (["assets_themes"] as const) : []),
    ],
    stopping: () => assetsArtState.stopping || assetsThemesState.stopping,
  });
  const { feedback } = run;
  const startJobRequest = createMutation(() => startAssetsMutation());
  const stopJobRequest = createMutation(() => stopAssetsMutation());
  const createScheduleRequest = createMutation(() => createAssetsScheduleMutation());
  const updateScheduleRequest = createMutation(() => updateAssetsScheduleMutation());
  const deleteScheduleRequest = createMutation(() => deleteAssetsScheduleMutation());
  const runScheduleRequest = createMutation(() => runAssetsScheduleMutation());
  const schedulesQuery = createQuery(() => ({
    ...listAssetsSchedulesOptions(),
    enabled: isActive,
  }));
  const scheduleController = new ScheduleController<AssetsRequest, AssetsScheduleResponse>({
    list: schedulesQuery,
    create: createScheduleRequest,
    update: updateScheduleRequest,
    remove: deleteScheduleRequest,
    run: runScheduleRequest,
  });

  /** Why the schedule cannot be saved, or null when it can. */
  let scheduleBlocker = $derived(
    config.useSidebarItems
      ? "A schedule runs over libraries or collections, not the sidebar's items"
      : (form.blocker ??
          (scheduleController.name.trim()
            ? config.scheduleCronExpression.trim()
              ? null
              : "Choose when it runs"
            : "Name the schedule")),
  );
  let canSaveSchedule = $derived(scheduleBlocker === null);

  $effect(() => {
    if (!librariesLoaded) return;
    config.save();
  });

  onMount(() => {
    onfooterchange?.(assetsFooter);
  });

  async function saveSchedule() {
    if (!canSaveSchedule) return;
    config.save();
    feedback.clear();
    await scheduleController.save(config.scheduleCronExpression, form.request());
  }

  function editSchedule(schedule: AssetsScheduleResponse) {
    scheduleController.beginEdit(schedule);
    form.applySchedule(schedule);
  }

  async function startJob() {
    return run.start(async () => {
      config.save();
      const result = await startJobRequest.mutateAsync({ body: form.request() });
      const messages: string[] = [];
      // An accepted run switches to results through its job state; a refused
      // one leaves the form exactly as it was.
      if (result.art !== "not_requested") assetsArtState.markStartAccepted();
      if (result.themes !== "not_requested") assetsThemesState.markStartAccepted();
      if (result.art === "already_running") messages.push("Art is already running.");
      if (result.themes === "already_running") messages.push("Themes are already running.");
      if (messages.length > 0) feedback.info(messages.join(" "));
    }, "Assets failed to start");
  }

  async function stopJob() {
    const body = buildAssetsStopRequest(assetsArtState.running, assetsThemesState.running);
    if (!body.art && !body.themes) return;
    return run.stop(async () => {
      await stopJobRequest.mutateAsync({ body });
      if (body.art) assetsArtState.markStopRequested();
      if (body.themes) assetsThemesState.markStopRequested();
    }, "Could not stop the assets job. Please retry.");
  }
</script>

{#if !run.hasResults}
  <CardColumn>
    <AssetDownloads />
    <AssetsConfigurationPanel
      {form}
      librariesLoading={!librariesLoaded && !librariesError}
      {librariesError}
      onretrylibraries={() => {
        void movieLibrariesQuery.refetch();
        void showLibrariesQuery.refetch();
      }}
      {catalogStatusError}
    />

    <AssetsSchedulePanel
      canSchedule={!config.useSidebarItems}
      scheduleCronExpression={config.scheduleCronExpression}
      controller={scheduleController}
      libraries={[...movieLibraries, ...showLibraries]}
      collections={form.collectionOptions}
      oncronchange={(value) => (config.scheduleCronExpression = value)}
      onedit={editSchedule}
    />
  </CardColumn>
{:else}
  <AssetsResultsView />
{/if}

{#snippet assetsFooter()}
  <JobFooter {run} onstop={stopJob}>
    {#snippet start()}
      <ScheduleSaveButton
        controller={scheduleController}
        blocker={scheduleBlocker}
        onsave={saveSchedule}
      />
      <PendingButton
        class="btn btn-primary"
        onclick={startJob}
        title={run.blocked ?? undefined}
        disabled={!!run.blocked}
        pending={run.starting}
        pendingLabel="Starting..."
      >
        <Image size={15} />
        Run now
      </PendingButton>
    {/snippet}
  </JobFooter>
{/snippet}
