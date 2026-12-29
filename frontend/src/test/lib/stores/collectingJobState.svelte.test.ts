import { describe, expect, it } from "vitest";
import { CollectingJobState } from "../../../lib/stores/collectingJobState.svelte";
import type { JobEvent } from "../../../generated/rest/types.gen";
import { auditEvent } from "../../helpers/fixtures";

type Finding = {
  id: number;
  kind?: string;
  done?: boolean;
};

/** The event of a run that found *findings*, the small ones these tests need. */
const found = (findings: Finding[], overrides: Partial<JobEvent> = {}) =>
  auditEvent("progress", { results: findings as unknown as JobEvent["results"], ...overrides });

/** A run that found *findings* so far, where finished ones can no longer be acted on. */
function selectionState(findings: Finding[]) {
  const state = new CollectingJobState<Finding>({
    groupsOf: (finding) => [[`kind:${finding.kind}`, `Kind ${finding.kind}`]],
    groupOrder: ["kind:b"],
    actionable: (finding) => !finding.done,
  });
  state.apply(found(findings));
  return state;
}

const selectedIds = (state: CollectingJobState<Finding>) =>
  state.selectedItems.map((item) => item.id);

describe("CollectingJobState selection", () => {
  it("toggles one finding, or a range from the one toggled last", () => {
    const state = selectionState([1, 2, 3, 4, 5].map((id) => ({ id })));

    state.setSelected(false);
    state.toggle(1);
    state.toggle(3, true);
    expect(selectedIds(state)).toEqual([2, 3, 4]);

    // The range takes the clicked finding's new state, in either direction.
    state.toggle(0, true);
    expect(selectedIds(state)).toEqual([1, 2, 3, 4]);
    state.toggle(2);
    state.toggle(3, true);
    expect(selectedIds(state)).toEqual([1, 2]);
  });

  it("starts a range at the clicked finding when nothing was toggled yet", () => {
    const state = selectionState([{ id: 1 }, { id: 2 }, { id: 3 }]);

    state.toggle(2, true);

    expect(selectedIds(state)).toEqual([1, 2]);
  });

  it("never selects findings that can no longer be acted on", () => {
    const state = selectionState([{ id: 1 }, { id: 2, done: true }, { id: 3 }]);
    expect(state.items.map((item) => item.selected)).toEqual([true, false, true]);

    state.setSelected(false);
    state.toggle(0);
    state.toggle(2, true);
    state.toggle(1);

    expect(state.items.map((item) => item.selected)).toEqual([true, false, true]);
    expect(state.actionableItems.map((item) => item.id)).toEqual([1, 3]);
  });

  it("selects the shown findings, and clears them all, also those hidden", () => {
    const state = selectionState([
      { id: 1, kind: "a" },
      { id: 2, kind: "b" },
      { id: 3, kind: "a" },
    ]);
    state.toggleGroup("kind:b");

    state.setSelected(false);
    expect(state.hiddenSelectedCount).toBe(0);
    state.setSelected(true);
    state.toggleGroup("kind:b");

    expect(selectedIds(state)).toEqual([1, 3]);
  });

  it("counts every finding per group, listed groups first, then by label", () => {
    const state = selectionState([
      { id: 1, kind: "c" },
      { id: 2, kind: "a", done: true },
      { id: 3, kind: "b" },
      { id: 4, kind: "a" },
    ]);

    expect(state.groups).toEqual([
      { key: "kind:b", label: "Kind b", count: 1, shown: true },
      { key: "kind:a", label: "Kind a", count: 2, shown: true },
      { key: "kind:c", label: "Kind c", count: 1, shown: true },
    ]);
  });

  it("acts only on shown findings and keeps a hidden one's check for later", () => {
    const state = selectionState([
      { id: 1, kind: "a" },
      { id: 2, kind: "b" },
      { id: 3, kind: "a" },
      { id: 4, kind: "b" },
    ]);

    state.toggleGroup("kind:b");

    expect(state.shown.map(({ place }) => place)).toEqual([0, 2]);
    expect(state.hiddenSelectedCount).toBe(2);
    expect(state.groups.find((group) => group.key === "kind:b")?.shown).toBe(false);
    expect(selectedIds(state)).toEqual([1, 3]);
    state.toggle(0);
    state.toggle(2, true);
    expect(selectedIds(state)).toEqual([]);
    expect(state.hiddenSelectedCount).toBe(2);

    state.toggleGroup("kind:b");
    expect(selectedIds(state)).toEqual([2, 4]);
  });

  it("forgets where a range starts when more findings arrive", () => {
    const state = selectionState([{ id: 1 }, { id: 2 }, { id: 3 }]);
    state.toggle(0);

    state.apply(found([{ id: 4 }], { results_total: 4 }));
    state.toggle(2, true);

    expect(selectedIds(state)).toEqual([2, 4]);
  });
});
