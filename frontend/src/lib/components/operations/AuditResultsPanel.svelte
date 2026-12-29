<script lang="ts">
  import { ASSET_LABELS, AUDIT_STATUS_LABELS } from "../../../generated/settings";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import JobPanel from "./JobPanel.svelte";
  import JobResultsList from "./JobResultsList.svelte";
  import ServerBadge from "../ui/ServerBadge.svelte";
  import type { AuditStatus } from "../../../generated/rest/types.gen";
  import { auditFixState } from "../../stores/auditFixState.svelte";
  import { auditState, type SelectableAuditResult } from "../../stores/auditState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { ASSET_TONES } from "../../utils/artTypes";
  import type { Tone } from "../../utils/tone";
  import { auditResultHref } from "../../features/operations/auditPopup";

  let selected = $derived(auditState.selectedItems);
  let selectedArtCount = $derived(selected.filter(({ kind }) => kind === "art").length);

  const STATUS_TONES: Partial<Record<AuditStatus, Tone>> = {
    phash_match: "success",
    phash_mismatch: "warning",
    error: "danger",
  };

  /** Close the popup over the page a link opens, unless it opens in another tab or window. */
  function closeWhenOpening(event: MouseEvent) {
    if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) uiState.closePopup();
  }

  /** A row being fixed whose outcome the server has not settled yet. */
  function awaitingServer(result: SelectableAuditResult): boolean {
    return auditFixState.pending.has(result.place) && !result.refreshed && !result.refresh_error;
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
    job={auditState}
    itemSize={76}
    noun="results"
    subtitle="{selectedArtCount} art, {selected.length - selectedArtCount} theme selected"
    emptyLabel="No audit results."
    locked={auditState.running || auditFixState.running}
    dimmed={(result) => result.refreshed}
    flagged={(result) => result.status !== "phash_match"}
  >
    {#snippet title(result)}
      {const href = $derived(auditResultHref(result))}
      {#if href}
        <a class="issue-name truncate" {href} title="Open {result.title}" onclick={closeWhenOpening}
          >{result.title}</a
        >
      {:else}
        <span class="issue-name truncate" title={result.title}>{result.title}</span>
      {/if}
      <span class="badge" data-tone={ASSET_TONES[result.art_type]}
        >{ASSET_LABELS[result.art_type]}</span
      >
      <span class="badge" data-tone={STATUS_TONES[result.status] ?? "muted"}>
        {AUDIT_STATUS_LABELS[result.status]}
      </span>
      {#if result.server_id != null}
        <ServerBadge serverId={result.server_id} name={result.server} />
      {/if}
      {#if result.hamming != null}
        <span class="badge" data-tone="accent">d={result.hamming}</span>
      {/if}
      {#if result.kind === "theme" && result.local_duration != null}
        <span class="badge" data-tone="muted">local {Math.round(result.local_duration)}s</span>
      {/if}
      {#if result.kind === "theme" && result.server_duration != null}
        <span class="badge" data-tone="muted">server {Math.round(result.server_duration)}s</span>
      {/if}
    {/snippet}
    {#snippet meta(result)}
      {#if result.reason}
        <span class="truncate" title={result.reason}>{result.reason}</span>
      {/if}
      {#if result.local_path}
        <span class="issue-folder truncate" title={result.local_path}>{result.local_path}</span>
      {/if}
      {#if result.refresh_error}
        <span class="status-err truncate" title={result.refresh_error}>{result.refresh_error}</span>
      {/if}
    {/snippet}
    {#snippet status(result)}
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
  </JobResultsList>
</JobPanel>
