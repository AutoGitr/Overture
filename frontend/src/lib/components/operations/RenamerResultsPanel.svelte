<script lang="ts">
  import { ASSET_LABELS } from "../../../generated/settings";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import JobPanel from "./JobPanel.svelte";
  import JobResultsList from "./JobResultsList.svelte";
  import { FALSE_POSITIVE_LABEL, renamerState } from "../../stores/renamerState.svelte";
  import { ASSET_TONES } from "../../utils/artTypes";
</script>

<JobPanel
  job={renamerState}
  unit="folders"
  stats={[
    { label: "issues", value: renamerState.found, title: "Files with a suggested new name" },
    { label: "errors", value: renamerState.count("Error"), tone: "danger" },
  ]}
>
  <JobResultsList
    job={renamerState}
    itemSize={72}
    noun="issues"
    subtitle="{renamerState.selectedItems.length} selected"
    emptyLabel="All assets are correctly named!"
    dimmed={(issue) => issue.renamed || issue.deleted}
    flagged={(issue) => issue.conflict}
  >
    {#snippet title(issue)}
      <span class="issue-name truncate" title={issue.current_path}>{issue.current_filename}</span>
      <span class="arrow">-&gt;</span>
      <span class="suggested truncate" title={issue.suggested_path}>{issue.suggested_filename}</span
      >
    {/snippet}
    {#snippet meta(issue)}
      <span class="badge" data-tone={ASSET_TONES[issue.type]}>{ASSET_LABELS[issue.type]}</span>
      {#if issue.potential_false_positive}
        <span
          class="badge"
          data-tone="warning"
          title="Only the file's shape suggests this type; its name does not. Check it before renaming."
          >Warning: {FALSE_POSITIVE_LABEL}</span
        >
      {/if}
      {#if issue.width && issue.height}
        <span class="badge" data-tone="muted">{issue.width}x{issue.height}</span>
      {/if}
      <span class="issue-folder truncate" title={issue.folder}
        >{issue.folder.split("/").slice(-2).join("/")}</span
      >
    {/snippet}
    {#snippet status(issue)}
      {#if issue.renamed}
        <span class="status-ok" title="Renamed successfully">OK</span>
      {:else if issue.deleted}
        <span class="status-ok" title="Deleted">Deleted</span>
      {:else if issue.conflict}
        <span
          class="conflict"
          title={issue.conflict_with
            ? `${issue.conflict_with} already fills this slot or is suggested for it`
            : "Another file already fills this slot"}
        >
          <TriangleAlert size={14} />
        </span>
      {:else if issue.rename_error}
        <span class="status-err" title={issue.rename_error}>Error</span>
      {/if}
    {/snippet}
  </JobResultsList>
</JobPanel>

<style>
  .conflict {
    color: var(--warning);
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .arrow {
    color: var(--text-tertiary);
    flex-shrink: 0;
  }

  .suggested {
    color: var(--accent);
    font-weight: 500;
  }
</style>
