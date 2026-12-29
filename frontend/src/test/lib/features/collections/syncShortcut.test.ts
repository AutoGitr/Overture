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

it.each([
  ["clears the last finished run's result, so the choice shows", { status: "cleared" }, false],
  [
    "opens beside a result that could not be cleared",
    () => new Response(null, { status: 404 }),
    true,
  ],
])("%s", async (_what, answer, kept) => {
  const { calls } = mockFetchRoutes({ "/api/job-snapshots/last": answer });
  syncState.apply(syncEvent("completed", { run_id: "last" }));
  await openSync({ groups: ["Films"] });
  expect(calls).toHaveLength(1);
  expect(syncState.hasRun).toBe(kept);
  expect(uiState.operationsTab).toBe("sync");
});
