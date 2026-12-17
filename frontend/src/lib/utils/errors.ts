import { isRecord } from "./guards";

/**
 * A message for the person using Overture. Request and job IDs stay in the
 * server log, where they help; in the interface they are noise.
 */
export function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error) return error;
  return fallback;
}

export function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

/** What a run's payload says went wrong, or *fallback* where it does not say. */
export function jobEventErrorMessage(event: unknown, fallback: string): string {
  const job = isRecord(event) && isRecord(event.job) ? event.job : {};
  return errorMessage(isRecord(job.error) ? job.error.message : null, fallback);
}
