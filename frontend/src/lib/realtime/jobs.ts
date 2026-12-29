import type { JobKind } from "../../generated/rest/types.gen";
import { JOB_KIND_LABELS } from "../../generated/settings";
import { JOB_STATES } from "../stores/jobStates.svelte";
import { notify } from "../stores/notificationState.svelte";

/** Say how a job's latest run ended; a run that is still going says nothing. */
export function announceEnding(kind: JobKind): void {
  const name = JOB_KIND_LABELS[kind];
  const run = `${name.slice(0, 1).toUpperCase()}${name.slice(1)}`;
  const { status, error } = JOB_STATES[kind];
  switch (status) {
    case "completed": {
      notify.success(`${run} finished.`);
      break;
    }
    case "stopped": {
      notify.info(`${run} stopped.`);
      break;
    }
    case "failed": {
      notify.error(error ?? "See its log in Operations.", { title: `${run} failed` });
      break;
    }
    // No default
  }
}
