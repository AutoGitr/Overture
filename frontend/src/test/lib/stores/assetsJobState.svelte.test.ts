import { describe, expect, it } from "vitest";
import { AssetsJobState } from "../../../lib/stores/assetsJobState.svelte";
import { assetsArtEvent } from "../../helpers/fixtures";

describe("AssetsJobState", () => {
  it("counts a target with a queued download as done once the download settled", () => {
    const state = new AssetsJobState();
    state.apply(assetsArtEvent("started"));
    expect([state.progress, state.downloading]).toEqual([0, false]);

    const queued = { total: 4, log_targets: { Queued: 2 } };
    state.apply(assetsArtEvent("progress", { ...queued, done: 3, settled: 0 }));
    expect([state.unsettled, state.progress, state.downloading]).toEqual([2, 25, false]);

    state.apply(assetsArtEvent("progress", { ...queued, done: 4, settled: 1 }));
    expect([state.unsettled, state.progress, state.downloading]).toEqual([1, 75, true]);

    state.apply(assetsArtEvent("progress", { ...queued, done: 4, settled: 2 }));
    expect([state.unsettled, state.progress, state.downloading]).toEqual([0, 100, false]);
  });

  it("downloads nothing more once the run was stopped", () => {
    const state = new AssetsJobState();

    state.apply(assetsArtEvent("stopped", { done: 1, total: 1, log_targets: { Queued: 1 } }));

    expect(state.downloading).toBe(false);
  });

  it("forgets the settled downloads with the run", () => {
    const state = new AssetsJobState();
    state.apply(assetsArtEvent("completed", { settled: 2, log_targets: { Queued: 2 } }));

    state.reset();

    expect(state.unsettled).toBe(0);
  });
});
