import { createMutation } from "@tanstack/svelte-query";
import { stopJob } from "../../../generated/rest/sdk.gen";
import { JOB_STATES } from "../../stores/jobStates.svelte";
import { libraryGate } from "../../stores/libraryGate.svelte";
import { createNotifier } from "../../stores/notificationState.svelte";
import { type Operation, OPERATIONS } from "../../stores/operations";
import type { OperationsTab } from "../../stores/uiState.svelte";
import { errorMessage } from "../../utils/errors";

/** What a tab's form decides about a run. */
type RunForm = {
  /** Why the form cannot start a run, if it cannot. */
  blocker: () => string | null;
  /** Ask the server for the run the form describes, and mark what it accepted. */
  start: () => Promise<void>;
};

/** What an operation's tab says about a run of it, and how it starts, stops and clears one. */
export class OperationRun {
  readonly feedback = createNotifier();
  /** A start request is on its way. */
  starting = $state(false);

  readonly operation: Operation;
  private readonly tab: OperationsTab;
  private readonly form: RunForm;

  constructor(tab: OperationsTab, form: RunForm) {
    this.operation = OPERATIONS[tab];
    this.tab = tab;
    this.form = form;
  }

  /** Stops the operation's running jobs. */
  readonly stop = createMutation(() => ({
    mutationFn: async () =>
      Promise.all(
        this.operation.jobs
          .filter((kind) => JOB_STATES[kind].running)
          .map(async (kind) => {
            await stopJob({ path: { kind } });
            JOB_STATES[kind].markStopRequested();
          }),
      ),
    onMutate: () => this.feedback.clear(),
    onError: (error: unknown) =>
      this.feedback.error(errorMessage(error, "Could not stop the run. Please retry.")),
  }));

  /** Clears the last results of the operation's jobs, unless another run replaced one first. */
  readonly clearResults = createMutation(() => ({
    mutationFn: async () =>
      Promise.all(
        this.operation.jobs
          .filter((kind) => JOB_STATES[kind].hasRun)
          .map(async (kind) => JOB_STATES[kind].clear()),
      ),
    onMutate: () => this.feedback.clear(),
    onError: (error: unknown) =>
      this.feedback.error(errorMessage(error, "Failed to clear results")),
  }));

  /** Why a run cannot start now: another operation running, else the form. */
  readonly blocked = $derived.by(() => libraryGate.blocked(this.tab) ?? this.form.blocker());

  /** A run exists, so its results show instead of the form. */
  get hasResults(): boolean {
    return this.operation.hasRun;
  }

  get running(): boolean {
    return this.operation.running;
  }

  get stopping(): boolean {
    return this.stop.isPending || this.operation.jobs.some((kind) => JOB_STATES[kind].stopping);
  }

  /** Start a run, unless one cannot start. */
  readonly start = async () => {
    if (this.blocked || this.starting) return;
    this.starting = true;
    await this.feedback.attempt(`${this.operation.label} could not start`, async () =>
      this.form.start(),
    );
    this.starting = false;
  };
}
