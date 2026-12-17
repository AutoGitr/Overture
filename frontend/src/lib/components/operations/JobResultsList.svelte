<script lang="ts" generics="T">
  import type { Snippet } from "svelte";
  import CheckCheck from "@lucide/svelte/icons/check-check";
  import ListRoom from "../ui/ListRoom.svelte";
  import LoadError from "../ui/LoadError.svelte";
  import ResultFilters from "./ResultFilters.svelte";
  import SelectAll from "../ui/SelectAll.svelte";
  import VirtualList from "../ui/VirtualList.svelte";
  import type { ResultGroup } from "../../utils/operations/resultGroups";

  let {
    rows,
    total,
    itemSize,
    noun,
    subtitle,
    emptyLabel,
    showEmpty,
    selectedCount,
    hiddenSelectedCount,
    actionableCount,
    groups,
    running,
    findings,
    onSelectAll,
    onToggleGroup,
    row,
  }: {
    /** The findings shown. */
    rows: T[];
    /** Every finding of the run, shown or hidden. */
    total: number;
    itemSize: number;
    /** What a finding is called, in the plural. */
    noun: string;
    /** What a finished run's selection holds. */
    subtitle: string;
    emptyLabel: string;
    showEmpty: boolean;
    /** Shown findings that are selected. */
    selectedCount: number;
    /** Checked findings that are hidden, and so left out of every action. */
    hiddenSelectedCount: number;
    /** Shown findings that can be selected. */
    actionableCount: number;
    /** The kinds findings are shown or hidden by. */
    groups: readonly ResultGroup[];
    running: boolean;
    /** Fetching the run's stored findings, and how it went. */
    findings: { loading: boolean; loadError: string; retry: () => void };
    /** Choose each shown finding, or clear them all. */
    onSelectAll: (checked: boolean) => void;
    onToggleGroup: (key: string) => void;
    row: Snippet<[T, number, string]>;
  } = $props();

  let itemCount = $derived(rows.length);
  let allSelected = $derived(actionableCount > 0 && selectedCount === actionableCount);
</script>

<!-- Two rows of its job panel: a fixed head, and the findings, down to two
     of them before they scroll. -->
<div class="findings-head">
  <div class="heading-row">
    <SelectAll
      checked={allSelected}
      indeterminate={selectedCount > 0 && !allSelected}
      disabled={running || actionableCount === 0}
      noun={allSelected ? noun : `shown ${noun}`}
      ontoggle={onSelectAll}
    >
      <span class="font-semibold">
        {itemCount === total ? `${total} ${noun}` : `${itemCount} of ${total} ${noun} shown`}
      </span>
    </SelectAll>
    {#if !running && total > 0}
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
  <ResultFilters label="Show {noun} by kind" {groups} ontoggle={onToggleGroup} />
</div>
<ListRoom rows={itemCount} rowHeight={itemSize} leastRows={2}>
  {#if itemCount > 0}
    <VirtualList {rows} {itemSize} overscanCount={3} followEnd={running} {row} />
  {:else}
    <div class="findings-empty">
      {#if findings.loading}
        <span>Loading results...</span>
      {:else if total > 0}
        <span>All {noun} are hidden by the filters above.</span>
      {:else if showEmpty && !findings.loadError}
        <CheckCheck size={20} />
        <span>{emptyLabel}</span>
      {:else if !findings.loadError}
        <span>Nothing found yet</span>
      {/if}
    </div>
  {/if}
  {#if findings.loadError}
    <LoadError message={findings.loadError} onretry={findings.retry} />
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
</style>
