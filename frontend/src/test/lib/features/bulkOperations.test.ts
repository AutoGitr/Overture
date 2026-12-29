import { expect, it, vi } from "vitest";
import {
  createNotifier,
  notificationState,
  type Notifier,
} from "../../../lib/stores/notificationState.svelte";
import {
  describeFailures,
  reportOutcome,
  runBulkCollections,
} from "../../../lib/features/bulkOperations";

it("batches large selections and preserves successful IDs and per-record errors", async () => {
  const ids = Array.from({ length: 1001 }, (_, index) => index + 1);
  const execute = vi
    .fn()
    .mockResolvedValueOnce({ collection_ids: ids.slice(0, 999), errors: { 1000: "Failed" } })
    .mockResolvedValueOnce({ collection_ids: [1001], errors: {} });
  const result = await runBulkCollections({ collection_ids: ids, operation: "delete" }, execute);
  expect(execute.mock.calls.map(([body]) => body.collection_ids.length)).toEqual([1000, 1]);
  expect(result.collection_ids).toEqual([...ids.slice(0, 999), 1001]);
  expect(result.errors).toEqual({ 1000: "Failed" });
});

it("leaves reasons past the third to the log, and names records it does not know by ID", () => {
  expect(
    describeFailures({ 1: "First", 2: "Second", 3: "Third", 4: "Fourth", 5: "Fifth" }, [
      { id: 1, title: "Alien" },
    ]),
  ).toBe("Alien: First; 2: Second; 3: Third; 2 more reasons in the log");
  expect(describeFailures({ 1: "Gone", 2: "Gone", 3: "Gone", 4: "Gone", 5: "Gone" }, [])).toBe(
    "1, 2, 3, and 2 more: Gone",
  );
});

it("says nothing when the user cancels, and why when the request itself fails", async () => {
  const feedback: Notifier = createNotifier();
  const success = vi.spyOn(feedback, "success");

  await reportOutcome(feedback, [], "Bulk operation failed", async () => null);
  expect(success).not.toHaveBeenCalled();
  expect(notificationState.toasts).toEqual([]);

  await reportOutcome(feedback, [], "Bulk operation failed", async () => {
    throw new Error("Could not reach Overture");
  });
  expect(notificationState.toasts.map((toast) => toast.message)).toEqual([
    "Could not reach Overture",
  ]);
});
