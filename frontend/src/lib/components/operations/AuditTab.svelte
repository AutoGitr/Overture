<script lang="ts">
  import { countOf } from "../../utils/plural";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import ShieldCheck from "@lucide/svelte/icons/shield-check";
  import { createMutation } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import type { ArtType } from "../../../generated/rest/types.gen";
  import { ITEM_ART_TYPES } from "../../../generated/settings";
  import {
    fixAuditFindingsMutation,
    startAuditMutation,
    stopAuditFixMutation,
    stopAuditMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ArtTypeFiltersCard from "./ArtTypeFiltersCard.svelte";
  import CardColumn from "../ui/CardColumn.svelte";
  import Checklist from "../ui/Checklist.svelte";
  import FolderScopeCard from "./FolderScopeCard.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import JobFooter from "./JobFooter.svelte";
  import AuditResultsPanel from "./AuditResultsPanel.svelte";
  import { confirmAction } from "../../stores/notificationState.svelte";
  import { auditFixState } from "../../stores/auditFixState.svelte";
  import { auditRowKey, auditState } from "../../stores/auditState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { ART_TYPES, assetsInScope } from "../../utils/artTypes";
  import { errorMessage } from "../../utils/errors";
  import { createFolderScope } from "../../features/operations/folderScope.svelte";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { isOneOf } from "../../utils/guards";
  import { flag, listOf } from "../../utils/storage";
  import { present } from "../../utils/present";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import {
    selectedArtAuditResults,
    selectedThemeAuditResults,
  } from "../../features/operations/auditPopup";

  let {
    isActive = false,
    onfooterchange,
  }: {
    isActive?: boolean;
    onfooterchange?: (footer: Snippet) => void;
  } = $props();

  const scope = createFolderScope("audit", () => isActive);
  const config = persistedState("audit", {
    artTypes: listOf(isOneOf(ART_TYPES), [...ART_TYPES]),
    checkThemes: flag(true),
    checkCollections: flag(false),
  });
  let checkCollections = $derived(
    settingsState.current.collections_supported && config.checkCollections,
  );
  let collectionArtTypes = $derived(config.artTypes.filter(isOneOf(ITEM_ART_TYPES)));
  /** The chosen art types the scope has files for. */
  let artTypes = $derived(
    assetsInScope(config.artTypes, { hasSelection: scope.hasSelection, hasShows: scope.hasShows }),
  );
  let checkThemes = $derived((scope.hasSelection || checkCollections) && config.checkThemes);
  let fixing = $derived(auditFixState.running);
  const run = new OperationRun("audit", {
    blocker: () => {
      if (!scope.ready) return "Loading the folders...";
      if (!scope.hasSelection && !checkCollections) {
        return "Choose a folder, the sidebar's titles or collections";
      }
      const checks =
        (scope.hasSelection && (artTypes.length > 0 || checkThemes)) ||
        (checkCollections && (collectionArtTypes.length > 0 || checkThemes));
      return checks ? null : "Choose an art type or themes";
    },
    results: () => ["audit"],
    stopping: () => (fixing ? auditFixState.stopping : auditState.stopping),
  });
  const { feedback } = run;
  const startAuditRequest = createMutation(() => startAuditMutation());
  const stopAuditRequest = createMutation(() => stopAuditMutation());
  const fixRequest = createMutation(() => fixAuditFindingsMutation());
  const stopFixRequest = createMutation(() => stopAuditFixMutation());

  let selectedArtResults = $derived(selectedArtAuditResults(auditState.selectedItems));
  let selectedThemeResults = $derived(selectedThemeAuditResults(auditState.selectedItems));
  let selectedCount = $derived(selectedArtResults.length + selectedThemeResults.length);

  onMount(() => {
    onfooterchange?.(auditFooter);
  });

  function toggleArtType(type: ArtType) {
    config.artTypes = toggleSelectedValue(config.artTypes, type);
  }

  async function startAudit() {
    return run.start(async () => {
      config.save();
      await startAuditRequest.mutateAsync({
        body: {
          art_types: [...new Set([...artTypes, ...(checkCollections ? collectionArtTypes : [])])],
          check_themes: checkThemes,
          check_collections: checkCollections,
          ...scope.request(),
        },
      });
      auditState.markStartAccepted();
    }, "Audit failed");
  }

  /** Stop the fix while one runs, else the audit. */
  async function stop() {
    return fixing
      ? run.stop(async () => {
          await stopFixRequest.mutateAsync({});
          auditFixState.markStopRequested();
        }, "Could not stop the fix. Please retry.")
      : run.stop(async () => {
          await stopAuditRequest.mutateAsync({});
          auditState.markStopRequested();
        }, "Could not stop the audit. Please retry.");
  }

  /**
   * Fix the selected rows in one background run: images are refreshed, and
   * themes have their server theme deleted first. Their earlier outcome is
   * cleared and they wait on the server until the job marks each verified or
   * failed.
   */
  async function fixSelected() {
    const snapshot = present(auditState.finished_at, "The audit's finish time");
    const art = selectedArtResults;
    const themes = selectedThemeResults;
    const itemThemes = themes.filter((result) => result.item_id != null);
    if (itemThemes.length > 0) {
      const confirmed = await confirmAction({
        title: `Delete ${countOf(itemThemes.length, "server theme")}?`,
        message:
          "The server then reloads each theme from your local file. Jellyfin and Emby may also delete the file behind the server's theme.",
        confirmLabel: "Delete",
        destructive: true,
      });
      if (!confirmed) return;
    }
    const keys = new Set([...art, ...themes].map(auditRowKey));
    auditFixState.markSubmitted([...keys]);
    auditState.clearRefreshErrors(keys);
    feedback.clear();
    try {
      const { status } = await fixRequest.mutateAsync({
        body: {
          snapshot_finished_at: snapshot,
          // Only rows naming a server copy to fix can be selected.
          targets: art.map((result) => ({
            art_type: result.art_type,
            item_id: result.item_id,
            collection_id: result.collection_id,
            season_id: result.season_id,
            server_id: result.server_id,
          })),
          themes: themes.map((result) => ({
            item_id: result.item_id,
            collection_id: result.collection_id,
            server_id: result.server_id,
            server_item_id: result.server_item_id,
            theme_id: result.theme_id,
          })),
        },
      });
      if (status === "already_running") {
        auditFixState.markSubmitted([]);
        feedback.warning("Wait for the current fix to finish.");
      } else {
        auditFixState.markStartAccepted();
      }
    } catch (error) {
      auditFixState.markSubmitted([]);
      feedback.error(errorMessage(error, "Refresh failed"));
    }
  }
</script>

{#if !run.hasResults}
  <CardColumn>
    <FolderScopeCard
      {scope}
      collections={settingsState.current.collections_supported ? collectionScope : undefined}
    />
    <ArtTypeFiltersCard
      artTypes={scope.hasSelection ? artTypes : collectionArtTypes}
      hasSelectedFolders={scope.hasSelection || checkCollections}
      hasShowFolders={scope.hasSelection && scope.hasShows}
      themeChecked={checkThemes}
      ontoggletype={toggleArtType}
      ontoggletheme={(value) => (config.checkThemes = value)}
    />
  </CardColumn>
{:else}
  <AuditResultsPanel
    selectedArtCount={selectedArtResults.length}
    selectedThemeCount={selectedThemeResults.length}
  />
{/if}

{#snippet collectionScope()}
  <Checklist
    label="Collections"
    groups={[]}
    allSelected={config.checkCollections}
    ontoggleall={(checked) => (config.checkCollections = checked)}
    notice={collectionHint}
  />
{/snippet}

{#snippet collectionHint()}
  <span class="hint"
    >Compares the posters, backgrounds and themes Overture holds for collections with what the
    server shows and plays.</span
  >
{/snippet}

{#snippet auditFooter()}
  <JobFooter {run} onstop={stop}>
    {#snippet start()}
      <PendingButton
        class="btn btn-primary"
        onclick={startAudit}
        title={run.blocked}
        disabled={!!run.blocked}
        pending={run.starting}
        pendingLabel="Starting..."
      >
        <ShieldCheck size={15} />
        Audit server
      </PendingButton>
    {/snippet}
    {#snippet runningNote()}
      {#if fixing}
        <span class="popup-footer-note" role="status">
          {auditFixState.planning
            ? "Fixing on the server..."
            : `Checking the server: ${auditFixState.done}/${auditFixState.total} settled`}
        </span>
      {/if}
    {/snippet}
    {#snippet finished()}
      {#if auditState.items.length > 0}
        <PendingButton
          class="btn btn-primary"
          onclick={fixSelected}
          title={selectedCount ? undefined : "Select the items to refresh"}
          disabled={selectedCount === 0}
          pending={fixRequest.isPending}
        >
          {#if fixRequest.isPending}
            <LoaderCircle size={15} class="animate-spin" />
          {:else}
            <RefreshCw size={15} />
          {/if}
          Refresh {countOf(selectedCount, "Item")}
        </PendingButton>
      {/if}
    {/snippet}
  </JobFooter>
{/snippet}
