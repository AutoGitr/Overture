<script lang="ts">
  import { delayedFlag } from "../../utils/delayedFlag.svelte";
  import { errorMessage } from "../../utils/errors";

  /** What a query says about its data, as `createQuery` returns it. */
  type StatusQuery = {
    data: unknown;
    error: unknown;
    isFetching: boolean;
    refetch: () => unknown;
  };

  let {
    label,
    query,
    hasData,
  }: {
    label: string;
    /** The query that loads the data, or every one it takes. */
    query: StatusQuery | StatusQuery[];
    /** Whether the page shows the data, when it can come from elsewhere than the query. */
    hasData?: boolean;
  } = $props();

  let queries = $derived([query].flat());
  let error = $derived(queries.find((each) => each.error)?.error);
  let loading = $derived(queries.some((each) => each.isFetching));
  let shown = $derived(hasData ?? queries.every((each) => each.data !== undefined));

  const showRetrying = delayedFlag(() => loading);
</script>

{#if error}
  <div class="data-status" role="alert">
    <span
      >{label}: {errorMessage(error, "Could not load data.")}
      {shown ? "Showing last loaded data." : "Data is unavailable."}</span
    >
    <button
      type="button"
      class="btn btn-ghost btn-sm"
      disabled={showRetrying.current}
      onclick={() => {
        if (!loading) for (const each of queries) void each.refetch();
      }}
    >
      {showRetrying.current ? "Retrying..." : `Retry ${label}`}
    </button>
  </div>
{/if}

<style>
  .data-status {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    font-size: var(--text-sm);
    color: var(--danger);
    background: var(--danger-muted);
    border: 1px solid oklch(from var(--danger) l c h / 0.25);
    border-radius: var(--radius-sm);
    overflow-wrap: anywhere;
  }

  .data-status span {
    flex: 1;
    min-width: min(200px, 100%);
  }
</style>
