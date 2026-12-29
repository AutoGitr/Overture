import { afterEach, describe, expect, it, vi } from "vitest";
import { CollectingJobState } from "../../../lib/stores/collectingJobState.svelte";
import { auditEvent } from "../../helpers/fixtures";
import type { JobEvent, JobResults, LifecycleStatus } from "../../../generated/rest/types.gen";

const { fetchResults } = vi.hoisted(() => ({
  fetchResults: vi.fn<(options: { path: { run_id: string } }) => Promise<JobResults>>(),
}));
vi.mock("../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../generated/rest/sdk.gen")>()),
  getJobResults: fetchResults,
}));

type Finding = {
  id: number;
};

/** An audit's event, whose findings are the small ones these tests need. */
const event = (
  status: LifecycleStatus,
  { results = [], ...overrides }: Omit<Partial<JobEvent>, "results"> & { results?: Finding[] } = {},
) => auditEvent(status, { results: results as unknown as JobEvent["results"], ...overrides });

const stored = (run: string, ids: number[]): JobResults => ({
  run_id: run,
  items: ids.map((id) => ({ id })),
});
const range = (count: number) => Array.from({ length: count }, (_, i) => i);
const ids = (state: CollectingJobState<Finding>) => state.items.map((item) => item.id);

function makeState() {
  return new CollectingJobState<Finding>({
    groupsOf: () => [],
    groupOrder: [],
  });
}

afterEach(() => {
  vi.resetAllMocks();
});

describe("a collecting job's findings", () => {
  it("keeps every streamed finding of a run without fetching any", () => {
    const state = makeState();
    state.apply(event("started", { run_id: "run", results_total: 0 }));

    for (let id = 0; id < 1000; id++) {
      state.apply(event("progress", { run_id: "run", results_total: id + 1, results: [{ id }] }));
    }

    expect(ids(state)).toEqual(range(1000));
    expect(fetchResults).not.toHaveBeenCalled();
  });

  it("keeps the findings unchecked during a run unchecked once the stored run is fetched", async () => {
    fetchResults.mockResolvedValueOnce(stored("run", range(3)));
    const state = makeState();
    state.apply(event("started", { run_id: "run", results_total: 0 }));
    state.apply(
      event("progress", { run_id: "run", results_total: 2, results: [{ id: 0 }, { id: 1 }] }),
    );
    state.toggle(1);

    state.apply(event("completed", { run_id: "run", results_total: 3 }));

    await vi.waitFor(() => expect(ids(state)).toEqual(range(3)));
    expect(state.items.map((item) => item.selected)).toEqual([true, false, true]);
  });

  it("fetches the whole run when a batch does not follow on from the findings held", async () => {
    fetchResults.mockResolvedValueOnce(stored("run", range(50)));
    const state = makeState();

    // Joining a run part way, after a reconnect.
    state.apply(event("progress", { run_id: "run", results_total: 50, results: [{ id: 49 }] }));

    await vi.waitFor(() => expect(ids(state)).toEqual(range(50)));
    expect(fetchResults).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ path: { run_id: "run" } }),
    );
    state.apply(event("progress", { run_id: "run", results_total: 51, results: [{ id: 50 }] }));
    expect(ids(state)).toEqual(range(51));
    expect(fetchResults).toHaveBeenCalledOnce();
  });

  it("fetches again while findings were stored during a fetch", async () => {
    const { promise, resolve: answer } = Promise.withResolvers<JobResults>();
    fetchResults.mockImplementationOnce(async () => promise);
    fetchResults.mockResolvedValueOnce(stored("run", range(3)));
    const state = makeState();
    state.apply(event("started", { run_id: "run" }));
    state.apply(event("progress", { run_id: "run", results_total: 2, results: [{ id: 1 }] }));
    // A batch while the fetch is answered waits for it.
    state.apply(event("progress", { run_id: "run", results_total: 3, results: [{ id: 2 }] }));

    answer(stored("run", range(2)));

    await vi.waitFor(() => expect(ids(state)).toEqual(range(3)));
    expect(fetchResults).toHaveBeenCalledTimes(2);
  });

  it("replaces the findings with the stored ones once the run ends", async () => {
    fetchResults.mockResolvedValueOnce(stored("run", [7, 8]));
    const state = makeState();
    state.apply(event("started", { run_id: "run" }));
    state.apply(event("progress", { run_id: "run", results_total: 1, results: [{ id: 7 }] }));

    state.apply(event("completed", { run_id: "run", results_total: 2 }));

    await vi.waitFor(() => expect(ids(state)).toEqual([7, 8]));
    expect(state.items.every((item) => item.selected)).toBe(true);
    expect(state.found).toBe(2);
  });

  it("drops a late answer for a run that was replaced", async () => {
    const { promise, resolve: answerOld } = Promise.withResolvers<JobResults>();
    fetchResults.mockImplementationOnce(async () => promise);
    const state = makeState();
    state.apply(event("completed", { run_id: "old", results_total: 1 }));

    state.apply(event("started", { run_id: "new", results_total: 0 }));
    state.apply(event("progress", { run_id: "new", results_total: 1, results: [{ id: 2 }] }));
    answerOld(stored("old", [1]));
    await Promise.resolve();
    await Promise.resolve();

    expect(ids(state)).toEqual([2]);
    expect(state.loading).toBe(false);
  });

  it("offers a retry when the stored findings fail to load", async () => {
    fetchResults.mockRejectedValueOnce(new Error("Connection lost"));
    const state = makeState();
    state.apply(event("completed", { run_id: "run", results_total: 1 }));
    await vi.waitFor(() => expect(state.loadError).toBe("Connection lost"));

    fetchResults.mockResolvedValueOnce(stored("run", [1]));
    state.retry();

    await vi.waitFor(() => expect(ids(state)).toEqual([1]));
    expect(state.loadError).toBe("");
  });
});
