<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import type { Snippet } from "svelte";
  import type { ArtMatchResponse, ArtType } from "../../../generated/rest/types.gen";
  import { saveMatchThreshold } from "../../utils/artwork/matchDistance";
  import { errorMessage } from "../../utils/errors";
  import { ASSET_LABELS, MATCH_THRESHOLD_MAX } from "../../../generated/settings";

  let {
    match,
    threshold = $bindable(),
    artType,
    saving,
    pending,
    onmatch,
    entry,
  }: {
    /** The last match: what it found, or why it failed. */
    match: { data: ArtMatchResponse | undefined; error: unknown };
    threshold: number;
    artType: ArtType;
    saving: boolean;
    /** A match runs, or is about to run on its own. */
    pending: boolean;
    /** Matches the art; null when there is nothing to match it against. */
    onmatch: (() => void) | null;
    /** The URL entry, when it is open. */
    entry?: Snippet;
  } = $props();

  const thresholdId = $props.id();
</script>

<div class="match-bar">
  <div class="status">
    {#if !onmatch && !saving}
      <span class="text-muted">Choose artwork to add this title</span>
    {:else if saving}
      <LoaderCircle size={14} class="animate-spin" />
      <span class="text-muted">Saving selected art...</span>
    {:else if pending}
      <LoaderCircle size={14} class="animate-spin" />
      <span class="text-muted">Matching...</span>
    {:else if match.error}
      <span>Error - {errorMessage(match.error, "unknown error")}</span>
    {:else if match.data}
      {#if match.data.matches.length > 0}
        <Check size={14} class="text-success" />
      {:else}
        <CircleAlert size={14} class="text-warning" />
      {/if}
      <span>{match.data.status}</span>
    {:else}
      <span class="text-muted">Run match to find candidates</span>
    {/if}
  </div>

  {@render entry?.()}

  {#if onmatch}
    <div class="controls">
      <div
        class="threshold"
        title="Maximum perceptual hash distance (0-{MATCH_THRESHOLD_MAX}). Lower is stricter."
      >
        <label for={thresholdId}>Distance &le;</label>
        <input
          id={thresholdId}
          type="number"
          class="number-input"
          min={0}
          max={MATCH_THRESHOLD_MAX}
          step="1"
          bind:value={threshold}
          onchange={() => (threshold = saveMatchThreshold(threshold))}
        />
      </div>
      <button
        type="button"
        class="btn btn-primary btn-sm"
        onclick={onmatch}
        disabled={saving || pending}
      >
        Match {ASSET_LABELS[artType].toLowerCase()}
      </button>
    </div>
  {/if}
</div>

<style>
  .match-bar {
    display: flex;
    align-items: center;
    gap: var(--space-2) var(--space-3);
    flex-wrap: wrap;
    padding: var(--space-2) var(--space-2) var(--space-2) var(--space-3);
    background: var(--bg-secondary);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
  }

  .status {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .controls {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  .threshold {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .threshold label {
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }

  .number-input {
    width: 38px;
    padding: var(--space-1);
  }
</style>
