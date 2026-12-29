<script lang="ts">
  import { countOf } from "../../utils/plural";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import { createMutation } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import type { ArtType } from "../../../generated/rest/types.gen";
  import { ITEM_ART_TYPES } from "../../../generated/settings";
  import {
    fixAuditFindingsMutation,
    startAuditMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ArtTypeFiltersCard from "./ArtTypeFiltersCard.svelte";
  import CardColumn from "../ui/CardColumn.svelte";
  import FolderScopeCard from "./FolderScopeCard.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import JobFooter from "./JobFooter.svelte";
  import AuditResultsPanel from "./AuditResultsPanel.svelte";
  import { confirmAction } from "../../stores/notificationState.svelte";
  import { auditFixState } from "../../stores/auditFixState.svelte";
  import { auditState } from "../../stores/auditState.svelte";
  import { ART_TYPES, assetsInScope } from "../../utils/artTypes";
  import { createFolderScope } from "../../features/operations/folderScope.svelte";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { persistedState } from "../../utils/persistedState.svelte";
  import { isOneOf } from "../../utils/guards";
  import { flag, listOf } from "../../utils/storage";
  import { toggleSelectedValue } from "../../utils/popupSelection";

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
  let checkCollections = $derived(config.checkCollections);
  let collectionArtTypes = $derived(config.artTypes.filter(isOneOf(ITEM_ART_TYPES)));
  /** The chosen art types the scope has files for. */
  let artTypes = $derived(
    assetsInScope(config.artTypes, { hasSelection: scope.hasSelection, hasShows: scope.hasShows }),
  );
  let checkThemes = $derived((scope.hasSelection || checkCollections) && config.checkThemes);
  let fixing = $derived(auditFixState.running);
  const run = new OperationRun("audit", {
    blocker() {
      if (!scope.ready) return "Loading the folders...";
      if (!scope.hasSelection && !checkCollections) {
        return "Choose a folder, the sidebar's titles or collections";
      }
      const checks =
        (scope.hasSelection && (artTypes.length > 0 || checkThemes)) ||
        (checkCollections && (collectionArtTypes.length > 0 || checkThemes));
      return checks ? null : "Choose an art type or themes";
    },
    async start() {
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
    },
  });
  const { feedback } = run;
  const startAuditRequest = createMutation(() => startAuditMutation());
  const fixRequest = createMutation(() => fixAuditFindingsMutation());

  let selected = $derived(auditState.selectedItems);

  onMount(() => {
    onfooterchange?.(auditFooter);
  });

  function toggleArtType(type: ArtType) {
    config.artTypes = toggleSelectedValue(config.artTypes, type);
  }

  /**
   * Fix the selected findings in one background run: images are refreshed, and
   * themes have their server theme deleted first. They wait on the server
   * until the run marks each verified or failed.
   */
  async function fixSelected() {
    const chosen = auditState.selection(selected);
    const deleted = selected.filter(({ kind, item_id }) => kind === "theme" && item_id != null);
    if (deleted.length > 0) {
      const confirmed = await confirmAction({
        title: `Delete ${countOf(deleted.length, "server theme")}?`,
        message:
          "The server then reloads each theme from your local file. Jellyfin and Emby may also delete the file behind the server's theme.",
        confirmLabel: "Delete",
        destructive: true,
      });
      if (!confirmed) return;
    }
    auditFixState.markSubmitted(chosen.findings);
    const started = await feedback.attempt("Refresh failed", async () => {
      const { status } = await fixRequest.mutateAsync({ body: chosen });
      if (status === "already_running") {
        auditFixState.markSubmitted([]);
        feedback.warning("Wait for the current fix to finish.");
      } else {
        auditFixState.markStartAccepted();
      }
    });
    if (!started) auditFixState.markSubmitted([]);
  }
</script>

{#if !run.hasResults}
  <CardColumn>
    <FolderScopeCard {scope} collections={collectionScope} />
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
  <AuditResultsPanel />
{/if}

{#snippet collectionScope()}
  <div>
    <label class="checkbox-group">
      <input type="checkbox" bind:checked={config.checkCollections} />
      <span>Collections</span>
    </label>
    <span class="hint"
      >Compares the posters, backgrounds and themes Overture holds for collections with what the
      server shows and plays.</span
    >
  </div>
{/snippet}

{#snippet auditFooter()}
  <JobFooter {run}>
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
          title={selected.length > 0 ? undefined : "Select the items to refresh"}
          disabled={selected.length === 0}
          pending={fixRequest.isPending}
        >
          {#if fixRequest.isPending}
            <LoaderCircle size={15} class="animate-spin" />
          {:else}
            <RefreshCw size={15} />
          {/if}
          Refresh {countOf(selected.length, "Item")}
        </PendingButton>
      {/if}
    {/snippet}
  </JobFooter>
{/snippet}
