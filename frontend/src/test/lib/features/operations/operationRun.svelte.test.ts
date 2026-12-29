import { beforeEach, expect, it, vi } from "vitest";
import { OperationRun } from "../../../../lib/features/operations/operationRun.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { auditState } from "../../../../lib/stores/auditState.svelte";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { auditEvent } from "../../../helpers/fixtures";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

function auditRun(blocker: string | null = null, start = vi.fn(async () => {})) {
  return construct(() => new OperationRun("audit", { blocker: () => blocker, start }));
}

beforeEach(() => {
  queryClient.clear();
  auditState.reset();
  notificationState.toasts = [];
});

it("starts only a run nothing blocks, once", async () => {
  const request = vi.fn(async () => {});
  await auditRun("Choose a folder", request).start();
  expect(request).not.toHaveBeenCalled();
  const run = auditRun(null, request);
  await Promise.all([run.start(), run.start()]);
  expect(request).toHaveBeenCalledOnce();
});

it("clears the results of its jobs that ran, or says why it could not", async () => {
  auditState.apply(
    auditEvent("completed", { run_id: "last", finished_at: "2026-01-01T00:00:00Z" }),
  );
  const run = auditRun();
  mockFetchRoutes({
    "/api/job-snapshots/last": () =>
      Response.json({ detail: "Job results are no longer available" }, { status: 404 }),
  });
  await expect(run.clearResults.mutateAsync()).rejects.toThrow("no longer available");
  expect(toastMessages()).toEqual(["Job results are no longer available"]);
  expect(auditState.hasRun).toBe(true);

  const { calls } = mockFetchRoutes({ "/api/job-snapshots/last": { status: "cleared" } });
  await run.clearResults.mutateAsync();
  expect(calls).toHaveLength(1);
  expect(auditState.hasRun).toBe(false);
});
