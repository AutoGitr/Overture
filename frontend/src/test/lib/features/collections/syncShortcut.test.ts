import { afterEach, expect, it } from "vitest";
import { openSync } from "../../../../lib/features/collections/syncShortcut";
import { syncState } from "../../../../lib/stores/jobStates.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { syncEvent } from "../../../helpers/fixtures";
import { mockFetchRoutes } from "../../../helpers/fetch";

afterEach(() => {
  syncState.reset();
  uiState.closePopup();
});

it("clears the last finished run's result, so the choice shows", async () => {
  const { calls } = mockFetchRoutes({ "/api/job-snapshots/sync": { status: "cleared" } });
  syncState.apply(syncEvent("completed"));
  expect(syncState.hasRun).toBe(true);
  await openSync({ groups: ["Films"] });
  expect(calls).toHaveLength(1);
  expect(syncState.hasRun).toBe(false);
  expect(uiState.operationsTab).toBe("sync");
});
