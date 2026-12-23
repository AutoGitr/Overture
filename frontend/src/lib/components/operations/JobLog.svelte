<script lang="ts">
  import type { JobLogEntry } from "../../../generated/ws";
  import type { JobLogFeed } from "../../stores/jobLogFeed.svelte";
  import { OUTCOME_TONES, logEntryTime } from "../../utils/operations/jobLog";
  import LoadError from "../ui/LoadError.svelte";
  import ResultFilters from "./ResultFilters.svelte";
  import ServerBadge from "../ui/ServerBadge.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import ListRoom from "../ui/ListRoom.svelte";
  import VirtualList from "../ui/VirtualList.svelte";

  let { feed }: { feed: JobLogFeed } = $props();

  const ROW_HEIGHT = 24;
</script>

<!-- Two rows of the panel's grid, whatever filters it offers: the filters,
     then the lines, down to three of them before they scroll. Servers filter
     only a run about more than one. -->
{#if feed.groups.length > 0}
  <div class="job-log-filters">
    <ResultFilters
      label="Show log lines by outcome"
      groups={feed.groups}
      ontoggle={(outcome) => feed.toggleOutcome(outcome)}
    />
    {#if feed.serverGroups.length > 1}
      <ResultFilters
        label="Show log lines by media server"
        groups={feed.serverGroups}
        ontoggle={(server) => feed.toggleServer(Number(server))}
      />
    {/if}
  </div>
{/if}
<ListRoom
  role="log"
  aria-label="Job log"
  rows={Math.max(feed.total, 1)}
  rowHeight={ROW_HEIGHT}
  leastRows={3}
  framed
>
  {#if feed.total > 0}
    <VirtualList
      rows={feed.rows}
      itemSize={ROW_HEIGHT}
      overscanCount={10}
      followEnd
      onVisibleRangeChange={(first, end) => feed.show(first, end)}
    >
      {#snippet row(entry: JobLogEntry | undefined, _index: number, style: string)}
        {#if entry}
          <div
            class="job-log-row"
            {style}
            title="{entry.server_id == null
              ? ''
              : `${settingsState.serverTitle(entry.server_id, entry.server)}: `}{entry.target} - {entry.reason}"
          >
            <time class="log-time" datetime={entry.at}>{logEntryTime(entry)}</time>
            <span class="log-outcome {OUTCOME_TONES[entry.outcome]}">{entry.outcome}</span>
            {#if entry.server_id != null}
              <ServerBadge serverId={entry.server_id} name={entry.server} />
            {/if}
            <span class="log-target">{entry.target}</span>
            <span class="log-reason">{entry.reason}</span>
          </div>
        {:else}
          <div class="job-log-row" {style} aria-hidden="true">
            <span class="log-placeholder"></span>
          </div>
        {/if}
      {/snippet}
    </VirtualList>
  {:else}
    <span class="log-empty">
      {feed.groups.length > 0 ? "No lines match the filters above" : "Nothing logged yet"}
    </span>
  {/if}
  {#if feed.error}
    <LoadError message={feed.error} onretry={() => feed.retry()} />
  {/if}
</ListRoom>

<style>
  .job-log-filters {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1) var(--space-3);
    min-width: 0;
  }

  .job-log-row {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    line-height: 1.7;
  }

  .job-log-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
    padding: 0 var(--space-1);
    box-sizing: border-box;
    white-space: nowrap;
  }

  .log-time {
    flex: none;
    color: var(--text-tertiary);
    font-variant-numeric: tabular-nums;
  }

  .log-outcome {
    flex: none;
    min-width: 10ch;
    padding: 0 var(--space-1);
    border-radius: var(--radius-sm);
    font-weight: 600;
    line-height: 18px;
    text-align: center;
  }

  .log-outcome.info {
    color: var(--info);
    background: var(--info-muted);
  }

  .log-outcome.success {
    color: var(--success);
    background: var(--success-muted);
  }

  .log-outcome.warning {
    color: var(--warning);
    background: var(--warning-muted);
  }

  .log-outcome.danger {
    color: var(--danger);
    background: var(--danger-muted);
  }

  .log-outcome.muted {
    color: var(--text-tertiary);
    background: var(--badge-muted-bg);
  }

  .log-target,
  .log-reason {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .log-target {
    flex: 0 1 auto;
    max-width: 50%;
    color: var(--text-primary);
  }

  .log-reason {
    flex: 1 1 0;
    color: var(--text-secondary);
  }

  .log-placeholder {
    flex: 1;
    height: 8px;
    border-radius: var(--radius-full);
    background: var(--badge-muted-bg);
  }

  .log-empty {
    margin: auto;
    color: var(--text-tertiary);
    font-family: var(--font-sans);
  }
</style>
