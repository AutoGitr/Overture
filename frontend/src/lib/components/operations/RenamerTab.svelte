<script lang="ts">
  import { countOf } from "../../utils/plural";
  import FolderPen from "@lucide/svelte/icons/folder-pen";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { createMutation } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import type { ServerAsset } from "../../../generated/rest/types.gen";
  import { SERVER_ASSETS } from "../../../generated/settings";
  import {
    deleteAssetsMutation,
    renameAssetsMutation,
    startScanMutation,
    stopScanMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ArtTypeFiltersCard from "./ArtTypeFiltersCard.svelte";
  import RenamerResultsPanel from "./RenamerResultsPanel.svelte";
  import CardColumn from "../ui/CardColumn.svelte";
  import FolderScopeCard from "./FolderScopeCard.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import JobFooter from "./JobFooter.svelte";
  import { renamerState } from "../../stores/renamerState.svelte";
  import { confirmAction } from "../../stores/notificationState.svelte";
  import { assetRenameRequests } from "../../features/operations/renamerPopup";
  import { assetsInScope } from "../../utils/artTypes";
  import { errorMessage } from "../../utils/errors";
  import { createFolderScope } from "../../features/operations/folderScope.svelte";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { isOneOf } from "../../utils/guards";
  import { listOf } from "../../utils/storage";
  import { present } from "../../utils/present";
  import { toggleSelectedValue } from "../../utils/popupSelection";

  let {
    isActive = false,
    onfooterchange,
  }: {
    isActive?: boolean;
    onfooterchange?: (footer: Snippet) => void;
  } = $props();

  const scope = createFolderScope("assetPopup", () => isActive);
  const config = persistedState("assetPopup", {
    artTypes: listOf(isOneOf(SERVER_ASSETS), [...SERVER_ASSETS]),
  });
  /** The chosen types the scope has files for. */
  let artTypes = $derived(
    assetsInScope(config.artTypes, { hasSelection: scope.hasSelection, hasShows: scope.hasShows }),
  );
  const run = new OperationRun("renamer", {
    blocker: () =>
      scope.ready
        ? scope.hasSelection
          ? artTypes.length === 0
            ? "Choose an asset type"
            : null
          : "Choose a folder or the sidebar's titles"
        : "Loading the folders...",
    results: () => ["renamer"],
    stopping: () => renamerState.stopping,
  });
  const { feedback } = run;
  const startScanRequest = createMutation(() => startScanMutation());
  const stopScanRequest = createMutation(() => stopScanMutation());
  const renameRequest = createMutation(() => renameAssetsMutation());
  const deleteRequest = createMutation(() => deleteAssetsMutation());
  let selectedIssues = $derived(renamerState.selectedItems);
  /** A conflict's slot is taken, so it can only be deleted. */
  let renameable = $derived(selectedIssues.filter((issue) => !issue.conflict));
  let busy = $derived(renameRequest.isPending || deleteRequest.isPending);

  onMount(() => {
    onfooterchange?.(renamerFooter);
  });

  function toggleArtType(type: ServerAsset) {
    config.artTypes = toggleSelectedValue(config.artTypes, type);
  }

  async function startScan() {
    return run.start(async () => {
      config.save();
      await startScanRequest.mutateAsync({ body: { art_types: artTypes, ...scope.request() } });
      renamerState.markStartAccepted();
    }, "Asset scan failed");
  }

  async function stopScan() {
    return run.stop(async () => {
      await stopScanRequest.mutateAsync({});
      renamerState.markStopRequested();
    }, "Could not stop the scan. Please retry.");
  }

  /** Which scan the results are of, as the server tells a newer one's apart. */
  const snapshot = () => present(renamerState.finished_at, "The scan's finish time");

  async function renameSelected() {
    feedback.clear();
    try {
      const { results } = await renameRequest.mutateAsync({
        body: {
          renames: assetRenameRequests(renameable),
          snapshot_finished_at: snapshot(),
        },
      });
      renamerState.applyRenameResults(results);
    } catch (error) {
      feedback.error(errorMessage(error, "Rename failed"));
    }
  }

  async function deleteSelected() {
    const finishedAt = snapshot();
    const files = countOf(selectedIssues.length, "file");
    const confirmed = await confirmAction({
      title: `Delete ${files}?`,
      message:
        "They are deleted from the media folders for good, and servers holding their titles reload them. Only JPEG, PNG and MP3 files are deleted.",
      confirmLabel: "Delete",
      destructive: true,
    });
    if (!confirmed) return;
    feedback.clear();
    try {
      const { results } = await deleteRequest.mutateAsync({
        body: {
          paths: selectedIssues.map((issue) => issue.current_path),
          snapshot_finished_at: finishedAt,
        },
      });
      renamerState.applyRenameResults(results);
    } catch (error) {
      feedback.error(errorMessage(error, "Delete failed"));
    }
  }
</script>

{#if !run.hasResults}
  <CardColumn>
    <FolderScopeCard {scope} />
    <ArtTypeFiltersCard
      {artTypes}
      hasSelectedFolders={scope.hasSelection}
      hasShowFolders={scope.hasShows}
      themeChecked={artTypes.includes("theme")}
      ontoggletype={toggleArtType}
      ontoggletheme={() => toggleArtType("theme")}
    />
  </CardColumn>
{:else}
  <RenamerResultsPanel />
{/if}

{#snippet renamerFooter()}
  <JobFooter {run} onstop={stopScan}>
    {#snippet start()}
      <PendingButton
        class="btn btn-primary"
        onclick={startScan}
        title={run.blocked}
        disabled={!!run.blocked}
        pending={run.starting}
        pendingLabel="Starting..."
      >
        <FolderPen size={15} />
        Scan
      </PendingButton>
    {/snippet}
    {#snippet finished()}
      {#if renamerState.items.length > 0}
        <PendingButton
          class="btn btn-secondary"
          onclick={deleteSelected}
          title={selectedIssues.length > 0 ? undefined : "Select the files to delete"}
          disabled={selectedIssues.length === 0 || busy}
          pending={deleteRequest.isPending}
        >
          {#if deleteRequest.isPending}
            <LoaderCircle size={15} class="animate-spin" />
          {:else}
            <Trash2 size={15} />
          {/if}
          Delete {countOf(selectedIssues.length, "File")}
        </PendingButton>
        <PendingButton
          class="btn btn-primary"
          onclick={renameSelected}
          title={renameable.length > 0 ? undefined : "Select files without a conflict to rename"}
          disabled={renameable.length === 0 || busy}
          pending={renameRequest.isPending}
        >
          {#if renameRequest.isPending}
            <LoaderCircle size={15} class="animate-spin" />
          {:else}
            <RefreshCw size={15} />
          {/if}
          Rename {countOf(renameable.length, "File")}
        </PendingButton>
      {/if}
    {/snippet}
  </JobFooter>
{/snippet}
