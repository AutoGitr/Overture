<script lang="ts">
  import type { Snippet } from "svelte";
  import type { OperationRun } from "../../features/operations/operationRun.svelte";
  import PendingButton from "../ui/PendingButton.svelte";

  /**
   * The footer every operation tab shares: its start button, Stop while one
   * runs, and Clear results once it has finished. A tab supplies only the
   * buttons it adds.
   */
  let {
    run,
    runningNote,
    schedules,
    finished,
  }: {
    run: OperationRun;
    /** Said beside Stop while the run works. */
    runningNote?: Snippet;
    /** Saves the form as a schedule, for an operation that has them. */
    schedules?: {
      editing: object | undefined;
      blocker: string | null;
      saving: boolean;
      save: () => Promise<void>;
    };
    /** Actions on the finished run's results. */
    finished?: Snippet;
  } = $props();
</script>

{#if !run.hasResults}
  {#if run.blocked}
    <span class="popup-footer-note" role="status">{run.blocked}</span>
  {/if}
  {#if schedules}
    <button
      type="button"
      class="btn btn-secondary"
      onclick={schedules.save}
      title={schedules.blocker}
      disabled={schedules.blocker !== null || schedules.saving}
    >
      {schedules.editing ? "Update schedule" : "Save schedule"}
    </button>
  {/if}
  <PendingButton
    class="btn btn-primary"
    onclick={run.start}
    title={run.blocked}
    disabled={!!run.blocked}
    pending={run.starting}
    pendingLabel="Starting..."
  >
    <run.operation.icon size={15} />
    {run.operation.startLabel}
  </PendingButton>
{:else if run.running}
  {@render runningNote?.()}
  <PendingButton class="btn btn-danger" onclick={() => run.stop.mutate()} pending={run.stopping}>
    {run.stopping ? "Stopping..." : "Stop"}
  </PendingButton>
{:else}
  {@render finished?.()}
  <PendingButton
    class="btn btn-ghost"
    onclick={() => run.clearResults.mutate()}
    pending={run.clearResults.isPending}
    pendingLabel="Clearing..."
  >
    Clear results
  </PendingButton>
{/if}
