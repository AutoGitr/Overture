<script lang="ts">
  import { ASSET_LABELS, AUDIT_STATUS_LABELS } from "../../../generated/settings";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import IssueRow from "./IssueRow.svelte";
  import JobPanel from "./JobPanel.svelte";
  import JobResultsList from "./JobResultsList.svelte";
  import ServerBadge from "../ui/ServerBadge.svelte";
  import type { AuditStatus } from "../../../generated/ws";
  import { auditFixState } from "../../stores/auditFixState.svelte";
  import {
    auditRowKey,
    auditState,
    type SelectableAuditResult,
  } from "../../stores/auditState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { ASSET_BADGES } from "../../utils/artTypes";
  import { auditResultHref } from "../../features/operations/auditPopup";

  let {
    selectedArtCount,
    selectedThemeCount,
  }: {
    selectedArtCount: number;
    selectedThemeCount: number;
  } = $props();

  let locked = $derived(auditState.running || auditFixState.running);

  const STATUS_BADGES: Partial<Record<AuditStatus, string>> = {
    phash_match: "badge-success",
    phash_mismatch: "badge-warning",
    error: "badge-danger",
  };

  /** Close the popup over the page a link opens, unless it opens in another tab or window. */
  function closeWhenOpening(event: MouseEvent) {
    if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) uiState.closePopup();
  }

  /** A row being fixed whose outcome the server has not settled yet. */
  function awaitingServer(result: SelectableAuditResult): boolean {
    return (
      auditFixState.pending.has(auditRowKey(result)) && !result.refreshed && !result.refresh_error
    );
  }
</script>

<JobPanel
  job={auditState}
  unit="files"
  stats={[
    {
      label: "mismatches",
      value: auditState.found,
      title: "Files that differ from what the server shows",
    },
    { label: "errors", value: auditState.count("Error"), tone: "danger" },
  ]}
>
  <JobResultsList
    itemCount={auditState.shown.length}
    total={auditState.items.length}
    itemSize={76}
    noun="results"
    subtitle="{selectedArtCount} art, {selectedThemeCount} theme selected"
    emptyLabel="No audit results."
    showEmpty={Boolean(auditState.finished_at)}
    selectedCount={auditState.selectedItems.length}
    hiddenSelectedCount={auditState.hiddenSelectedCount}
    actionableCount={auditState.actionableItems.length}
    groups={auditState.groups}
    running={locked}
    findings={auditState}
    onSelectAll={(checked) => auditState.setSelected(checked)}
    onToggleGroup={(key) => auditState.toggleGroup(key)}
  >
    {#snippet row(idx: number, style: string)}
      {const shown = $derived(auditState.shown[idx])}
      {#if shown}
        {const { index, item: result } = $derived(shown)}
        <IssueRow
          {style}
          checked={result.selected && auditState.isActionable(result)}
          disabled={locked || !auditState.isActionable(result)}
          dimmed={result.refreshed}
          flagged={result.status !== "phash_match"}
          ontoggle={(range) => auditState.toggle(index, range)}
        >
          {#snippet title()}
            {const href = $derived(auditResultHref(result))}
            {#if href}
              <a
                class="issue-name truncate"
                {href}
                title="Open {result.title}"
                onclick={closeWhenOpening}>{result.title}</a
              >
            {:else}
              <span class="issue-name truncate" title={result.title}>{result.title}</span>
            {/if}
            <span class="badge {ASSET_BADGES[result.art_type]}"
              >{ASSET_LABELS[result.art_type]}</span
            >
            <span class="badge {STATUS_BADGES[result.status] ?? 'badge-muted'}">
              {AUDIT_STATUS_LABELS[result.status]}
            </span>
            {#if result.server_id != null}
              <ServerBadge serverId={result.server_id} name={result.server} />
            {/if}
            {#if result.hamming != null}
              <span class="badge badge-accent">d={result.hamming}</span>
            {/if}
            {#if result.kind === "theme" && result.local_duration != null}
              <span class="badge badge-muted">local {Math.round(result.local_duration)}s</span>
            {/if}
            {#if result.kind === "theme" && result.server_duration != null}
              <span class="badge badge-muted">server {Math.round(result.server_duration)}s</span>
            {/if}
          {/snippet}
          {#snippet meta()}
            {#if result.reason}
              <span class="truncate" title={result.reason}>{result.reason}</span>
            {/if}
            {#if result.local_path}
              <span class="issue-folder truncate" title={result.local_path}
                >{result.local_path}</span
              >
            {/if}
            {#if result.refresh_error}
              <span class="status-err truncate" title={result.refresh_error}
                >{result.refresh_error}</span
              >
            {/if}
          {/snippet}
          {#snippet status()}
            {#if result.refreshed}
              <span class="status-ok" title="The media server now shows the local file">Fixed</span>
            {:else if result.refresh_error}
              <span class="status-err" title={result.refresh_error}>Not fixed</span>
            {:else if awaitingServer(result)}
              <span title="Waiting for the media server to show the local file">
                <LoaderCircle size={14} class="animate-spin" />
              </span>
            {/if}
          {/snippet}
        </IssueRow>
      {/if}
    {/snippet}
  </JobResultsList>
</JobPanel>
