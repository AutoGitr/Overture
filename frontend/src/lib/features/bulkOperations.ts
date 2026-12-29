import type {
  BulkCollectionOperation,
  BulkCollectionOperationResult,
} from "../../generated/rest/types.gen";
import { MAX_COLLECTION_IDS } from "../../generated/settings";
import type { Notifier } from "../stores/notificationState.svelte";
import { countOf, listOf } from "../utils/plural";

/** A request the popup owns, so its other actions wait while one runs. */
export type BulkRequest<TBody, TResult> = {
  mutateAsync: (variables: { body: TBody }) => Promise<TResult>;
  isPending: boolean;
  variables: { body: TBody } | undefined;
};

/** What a bulk operation did, and why it could not change the records in *errors*, by ID. */
export type BulkOutcome = { done: string; errors: Record<string, string> };

export type Named = { id: number; title: string };

/** How many titles a reason names, and how many reasons a message gives. */
const NAMED = 3;

/** The records that failed, by reason: "A, B, and 4 more: the server refused it". */
export function describeFailures(errors: BulkOutcome["errors"], records: readonly Named[]): string {
  const titles = new Map(records.map((record) => [String(record.id), record.title]));
  const reasons = [...Map.groupBy(Object.entries(errors), ([, reason]) => reason)];
  const shown = reasons.slice(0, NAMED).map(([reason, failed]) => {
    const names = failed.slice(0, NAMED).map(([id]) => titles.get(id) ?? id);
    if (failed.length > NAMED) names.push(`${failed.length - NAMED} more`);
    return `${listOf(names)}: ${reason}`;
  });
  if (reasons.length > NAMED) {
    shown.push(`${countOf(reasons.length - NAMED, "more reason")} in the log`);
  }
  return shown.join("; ");
}

/**
 * Run an operation on records and say, in one notice, what it did and what failed.
 *
 * @param records Names the records in the notice, where there are several.
 * @param failure What to say when the request itself fails without a reason.
 * @param run Resolves `null` when the user cancelled.
 */
export async function reportOutcome(
  feedback: Notifier,
  records: readonly Named[],
  failure: string,
  run: () => Promise<BulkOutcome | null>,
): Promise<void> {
  await feedback.attempt(failure, async () => {
    const outcome = await run();
    if (!outcome) return;
    const reasons = Object.values(outcome.errors);
    const [reason] = reasons;
    if (reason === undefined) feedback.success(outcome.done);
    else {
      feedback.error(
        records.length === 1
          ? reason
          : `${outcome.done} ${reasons.length} failed: ${describeFailures(outcome.errors, records)}`,
      );
    }
  });
}

/** Keep large filtered selections within the API's request limit. */
export async function runBulkCollections(
  body: BulkCollectionOperation,
  execute: (body: BulkCollectionOperation) => Promise<BulkCollectionOperationResult>,
): Promise<BulkCollectionOperationResult> {
  const result: BulkCollectionOperationResult = { collection_ids: [], errors: {} };
  for (let offset = 0; offset < body.collection_ids.length; offset += MAX_COLLECTION_IDS) {
    const batch = await execute({
      ...body,
      collection_ids: body.collection_ids.slice(offset, offset + MAX_COLLECTION_IDS),
    });
    result.collection_ids.push(...batch.collection_ids);
    Object.assign(result.errors, batch.errors);
  }
  return result;
}
