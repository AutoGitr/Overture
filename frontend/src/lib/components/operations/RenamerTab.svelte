<script lang="ts">
  import { countOf } from "../../utils/plural";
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
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ArtTypeFiltersCard from "./ArtTypeFiltersCard.svelte";
  import RenamerResultsPanel from "./RenamerResultsPanel.svelte";
  import CardColumn from "../ui/CardColumn.svelte";
  import FolderScopeCard from "./FolderScopeCard.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import JobFooter from "./JobFooter.svelte";
  import { renamerState } from "../../stores/renamerState.svelte";
  import { confirmAction } from "../../stores/notificationState.svelte";
  import { assetsInScope } from "../../utils/artTypes";
  import { createFolderScope } from "../../features/operations/folderScope.svelte";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { isOneOf } from "../../utils/guards";
  import { listOf } from "../../utils/storage";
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
    blocker() {
      if (!scope.ready) return "Loading the folders...";
      if (!scope.hasSelection) return "Choose a folder or the sidebar's titles";
      return artTypes.length > 0 ? null : "Choose an asset type";
    },
    async start() {
      config.save();
      await startScanRequest.mutateAsync({ body: { art_types: artTypes, ...scope.request() } });
      renamerState.markStartAccepted();
    },
  });
  const { feedback } = run;
  const startScanRequest = createMutation(() => startScanMutation());
  const renameRequest = createMutation(() => renameAssetsMutation());
  const deleteRequest = createMutation(() => deleteAssetsMutation());
  let selectedIssues = $derived(renamerState.selectedItems);
  /** A conflict's slot is taken, so it can only be deleted. */
  let renameable = $derived(selectedIssues.filter((issue) => !issue.conflict));
  /** A change is under way, or what it did is still being read. */
  let busy = $derived(renameRequest.isPending || deleteRequest.isPending || renamerState.loading);

  onMount(() => {
    onfooterchange?.(renamerFooter);
  });

  function toggleArtType(type: ServerAsset) {
    config.artTypes = toggleSelectedValue(config.artTypes, type);
  }

  async function renameSelected() {
    await feedback.attempt("Rename failed", async () =>
      renameRequest.mutateAsync({ body: renamerState.selection(renameable) }),
    );
  }

  async function deleteSelected() {
    const chosen = renamerState.selection(selectedIssues);
    const confirmed = await confirmAction({
      title: `Delete ${countOf(selectedIssues.length, "file")}?`,
      message:
        "They are deleted from the media folders for good, and servers holding their titles reload them. Only JPEG, PNG and MP3 files are deleted.",
      confirmLabel: "Delete",
      destructive: true,
    });
    if (!confirmed) return;
    await feedback.attempt("Delete failed", async () =>
      deleteRequest.mutateAsync({ body: chosen }),
    );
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
  <JobFooter {run}>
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
