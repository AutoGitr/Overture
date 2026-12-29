<script lang="ts" generics="T">
  import type { Snippet } from "svelte";
  import CheckCheck from "@lucide/svelte/icons/check-check";
  import ListRoom from "../ui/ListRoom.svelte";
  import LoadError from "../ui/LoadError.svelte";
  import ResultFilters from "./ResultFilters.svelte";
  import SelectAll from "../ui/SelectAll.svelte";
  import VirtualList from "../ui/VirtualList.svelte";
  import type { CollectingJobState, Selectable } from "../../stores/collectingJobState.svelte";

  type Finding = Selectable<T>;

  let {
    job,
    itemSize,
    noun,
    subtitle,
    emptyLabel,
    locked = job.running,
    dimmed,
    flagged,
    title,
    meta,
    status,
  }: {
    job: CollectingJobState<T>;
    itemSize: number;
    /** What a finding is called, in the plural. */
    noun: string;
    /** What a finished run's selection holds. */
    subtitle: string;
    /** Said when a finished run found nothing. */
    emptyLabel: string;
    /** Findings cannot be selected now. */
    locked?: boolean;
    /** Whether a finding is settled. */
    dimmed: (finding: Finding) => boolean | null;
    /** Whether a finding needs attention. */
    flagged: (finding: Finding) => boolean | null;
    /** A row's first line: what was found. */
    title: Snippet<[Finding]>;
    /** A row's second line: where, and what is known about it. */
    meta: Snippet<[Finding]>;
    status: Snippet<[Finding]>;
  } = $props();

  let total = $derived(job.items.length);
  let shownCount = $derived(job.shown.length);
  let actionableCount = $derived(job.actionableItems.length);
  let selectedCount = $derived(job.selectedItems.length);
  let hiddenSelectedCount = $derived(job.hiddenSelectedCount);
  let allSelected = $derived(actionableCount > 0 && selectedCount === actionableCount);
</script>

<!-- Two rows of its job panel: a fixed head, and the findings, down to two
     of them before they scroll. -->
<div class="findings-head">
  <div class="heading-row">
    <SelectAll
      checked={allSelected}
      indeterminate={selectedCount > 0 && !allSelected}
      disabled={locked || actionableCount === 0}
      noun={allSelected ? noun : `shown ${noun}`}
      ontoggle={(checked) => job.setSelected(checked)}
    >
      <span class="font-semibold">
        {shownCount === total ? `${total} ${noun}` : `${shownCount} of ${total} ${noun} shown`}
      </span>
    </SelectAll>
    {#if !locked && total > 0}
      <span class="hint">
        {subtitle}
        {#if hiddenSelectedCount > 0}
          <span class="hidden-selected">
            &middot; {hiddenSelectedCount} more checked but hidden, so left out
          </span>
        {/if}
      </span>
    {/if}
  </div>
  <ResultFilters
    label="Show {noun} by kind"
    groups={job.groups}
    ontoggle={(key) => job.toggleGroup(key)}
  />
</div>
<ListRoom rows={shownCount} rowHeight={itemSize} leastRows={2}>
  {#if shownCount > 0}
    <VirtualList rows={job.shown} {itemSize} overscanCount={3} followEnd={locked}>
      {#snippet row(finding: Finding, _position: number, style: string)}
        {const disabled = $derived(locked || !job.isActionable(finding))}
        <!-- A link in a snippet opens what it names; it never ticks the row. -->
        <!-- The label fills the list's slot; the gap below the row is its padding. -->
        <label class="slot" {style}>
          <span
            class={[
              "issue",
              { dimmed: dimmed(finding), flagged: flagged(finding), actionable: !disabled },
            ]}
          >
            <span class="checkbox">
              <input
                type="checkbox"
                checked={finding.selected && job.isActionable(finding)}
                {disabled}
                onclick={(event) => job.toggle(finding.place, event.shiftKey)}
              />
            </span>
            <span class="details">
              <span class="line">{@render title(finding)}</span>
              <span class="line">{@render meta(finding)}</span>
            </span>
            <span class="status">{@render status(finding)}</span>
          </span>
        </label>
      {/snippet}
    </VirtualList>
  {:else}
    <div class="findings-empty">
      {#if job.loading}
        <span>Loading results...</span>
      {:else if total > 0}
        <span>All {noun} are hidden by the filters above.</span>
      {:else if job.finished_at && !job.loadError}
        <CheckCheck size={20} />
        <span>{emptyLabel}</span>
      {:else if !job.loadError}
        <span>Nothing found yet</span>
      {/if}
    </div>
  {/if}
  {#if job.loadError}
    <LoadError message={job.loadError} onretry={() => job.retry()} />
  {/if}
</ListRoom>

<style>
  .findings-head {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .hidden-selected {
    color: var(--warning);
  }

  .findings-empty {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    padding: var(--space-2);
    color: var(--text-secondary);
    font-size: var(--text-sm);
    text-align: center;
  }

  .slot {
    display: block;
    padding-bottom: var(--space-1);
    box-sizing: border-box;
  }

  .issue {
    display: grid;
    /* The status takes the width of its word, so it never spills out. */
    grid-template-columns: 20px minmax(0, 1fr) minmax(24px, auto);
    align-items: center;
    gap: var(--space-2);
    height: 100%;
    padding: var(--space-2);
    border-radius: var(--radius-sm);
    background: var(--bg-secondary);
    font-size: var(--text-xs);
    box-sizing: border-box;
  }

  .dimmed {
    opacity: 0.5;
  }

  .flagged {
    border-left: 2px solid var(--warning);
  }

  .actionable {
    cursor: pointer;
  }

  @media (hover: hover) {
    .actionable:hover {
      background: var(--bg-tertiary);
    }
  }

  .checkbox,
  .status {
    display: flex;
    align-items: center;
  }

  .status {
    justify-content: center;
    white-space: nowrap;
  }

  .details {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  /* A line too narrow for its badges cuts them at its column's edge rather
     than run under the status. */
  .line {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
    overflow: clip;
  }

  /* The lines are the panels' snippets, so their shared parts are styled here.
     Badges keep their size; names give way only to them, and a folder takes
     whatever room the line has left. */
  .issue :global {
    .badge {
      flex: none;
    }

    .issue-name {
      flex: 0 1 auto;
      color: var(--text-secondary);
    }

    /* Badges alone can fill a narrow line, so a name there keeps up to half. */
    @media (max-width: 480px) {
      .issue-name {
        flex: none;
        max-width: 50%;
      }
    }

    a.issue-name {
      color: var(--accent);
    }

    .issue-folder {
      flex: 1 1 auto;
      color: var(--text-tertiary);
    }

    .status-ok {
      color: var(--success);
      font-weight: 700;
    }

    .status-err {
      color: var(--danger);
      font-weight: 700;
    }
  }
</style>
