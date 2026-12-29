<script lang="ts">
  import type { Snippet } from "svelte";
  import type { RemovalTarget } from "../../../generated/rest/types.gen";
  import { confirmAction, type Notifier } from "../../stores/notificationState.svelte";
  import type { AssetRemover } from "../../features/assetRemoval";
  import { reportOutcome } from "../../features/bulkOperations";
  import { countOf } from "../../utils/plural";
  import PopupSection from "../ui/PopupSection.svelte";

  /** A button with the count of records it changes: its label, count, what it does and its look. */
  type BulkAction = Snippet<[string, number, () => Promise<void>, string?]>;
  type Changed = { ids: number[]; errors: Record<string, string> };

  /** The operations every kind of record takes, on all the filters and search match. */
  let {
    noun,
    records,
    target,
    ready,
    busy,
    progress,
    artNote = "",
    remover,
    feedback,
    onmonitor,
    children,
  }: {
    /** What one record is called, such as "movie". */
    noun: string;
    records: readonly { id: number; title: string; monitored: boolean }[];
    /** The records as the server reads them when asked what a removal can remove. */
    target: (ids: number[]) => Omit<RemovalTarget, "asset">;
    /** Whether the matching records are loaded, so counts are real. */
    ready: boolean;
    busy: boolean;
    /** What a running request of its own operations is doing. */
    progress: string | null;
    /** What removing art covers besides each record's own. */
    artNote?: string;
    remover: AssetRemover;
    feedback: Notifier;
    onmonitor: (monitored: boolean, ids: number[]) => Promise<Changed>;
    /** Operations only this kind of record takes, each drawn as the others are. */
    children?: Snippet<[BulkAction]>;
  } = $props();

  let doing = $derived(remover.removing ? "Removing" : progress);
  let filteredNoun = $derived(`filtered ${noun}`);
  let monitored = $derived(records.filter((record) => record.monitored));
  let unmonitored = $derived(records.filter((record) => !record.monitored));

  async function setMonitored(value: boolean) {
    const changing = value ? unmonitored : monitored;
    const word = value ? "Monitor" : "Unmonitor";
    await reportOutcome(feedback, changing, `Failed to ${word.toLowerCase()}`, async () => {
      const confirmed = await confirmAction({
        title: `${word} ${countOf(changing.length, filteredNoun)}?`,
        message: value
          ? "Asset workflows will include them."
          : "Asset workflows will skip them unless unmonitored items are included.",
        confirmLabel: word,
      });
      if (!confirmed) return null;
      const { ids, errors } = await onmonitor(
        value,
        changing.map((record) => record.id),
      );
      return { done: `${word}ed ${countOf(ids.length, noun)}.`, errors };
    });
  }

  async function remove(asset: "art" | "theme") {
    const what = asset === "art" ? `art${artNote}` : "themes";
    await remover.remove(
      records,
      { asset, ...target(records.map((record) => record.id)) },
      (count) => `the ${what} of ${countOf(count, filteredNoun)}`,
    );
  }
</script>

{#snippet action(
  label: string,
  count: number,
  onclick: () => Promise<void>,
  look = "btn-secondary",
)}
  <button
    type="button"
    class={["btn btn-sm", look]}
    disabled={count === 0 || busy || !ready}
    {onclick}
  >
    {label} <span class="operation-count">{count}</span>
  </button>
{/snippet}

<PopupSection
  label="Bulk operations"
  description={ready
    ? `For the ${countOf(records.length, noun)} the filters and search match. Local files are kept.`
    : `Matching ${noun}s are unavailable or still loading.`}
>
  <div class="action-card-buttons">
    {@render action("Monitor", unmonitored.length, async () => setMonitored(true))}
    {@render action("Unmonitor", monitored.length, async () => setMonitored(false))}
    {@render action("Remove art", records.length, async () => remove("art"))}
    {@render action("Remove themes", records.length, async () => remove("theme"))}
    {@render children?.(action)}
  </div>
  {#if doing}
    <p class="action-feedback" role="status">{doing}...</p>
  {/if}
</PopupSection>

<style>
  /* Even pairs; the destructive action takes a line of its own, last. */
  .action-card-buttons {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: var(--space-2);
  }
  .action-card-buttons > :global(.btn-danger) {
    grid-column: 1 / -1;
  }
  .operation-count {
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    opacity: 0.75;
  }
  .action-feedback {
    margin-top: var(--space-1);
    font-size: var(--text-xs);
  }
</style>
