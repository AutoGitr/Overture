import { beforeEach, expect, it, vi } from "vitest";
import { OperationRun } from "../../../../lib/features/operations/operationRun.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { auditState } from "../../../../lib/stores/auditState.svelte";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

function auditRun(blocker: string | null = null) {
  return construct(
    () =>
      new OperationRun("audit", {
        blocker: () => blocker,
        results: () => ["audit"],
        stopping: () => false,
      }),
  );
}

beforeEach(() => {
  queryClient.clear();
  auditState.reset();
  notificationState.toasts = [];
});

it("starts only a run nothing blocks, once", async () => {
  const request = vi.fn(async () => {});
  await auditRun("Choose a folder").start(request, "Could not start");
  expect(request).not.toHaveBeenCalled();
  const run = auditRun();
  await Promise.all([run.start(request, "Could not start"), run.start(request, "Could not start")]);
  expect(request).toHaveBeenCalledOnce();
});

it("asks a run to stop once", async () => {
  const request = vi.fn(async () => {});
  const run = auditRun();
  await Promise.all([run.stop(request, "Could not stop"), run.stop(request, "Could not stop")]);
  expect(request).toHaveBeenCalledOnce();
  expect(run.stopping).toBe(false);
});

it("says when the results changed since, or could not be cleared", async () => {
  auditState.finished_at = "2026-01-01T00:00:00Z";
  mockFetchRoutes({ "/api/job-snapshots/audit": { status: "stale" } });
  const run = auditRun();
  await expect(run.clearResults.mutateAsync()).resolves.toBe(false);
  expect(toastMessages()).toEqual(["Results changed; reopen the popup before clearing."]);

  mockFetchRoutes({
    "/api/job-snapshots/audit": () => Response.json({ detail: "Refused" }, { status: 400 }),
  });
  await expect(run.clearResults.mutateAsync()).rejects.toThrow("Refused");
  expect(toastMessages()).toEqual(["Refused"]);
  auditState.reset();
});
