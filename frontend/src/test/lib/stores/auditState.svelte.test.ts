import { beforeEach, describe, expect, it } from "vitest";
import { auditEvent, auditResult as fixtureResult } from "../../helpers/fixtures";
import type { AuditResult } from "../../../generated/ws";
import { auditState } from "../../../lib/stores/auditState.svelte";

function auditResult(overrides: Partial<AuditResult> = {}): AuditResult {
  return {
    ...fixtureResult(),
    kind: "art",
    item_id: 1,
    art_type: "poster",
    status: "phash_mismatch",
    title: "Alien",
    ...overrides,
  };
}

describe("auditState", () => {
  beforeEach(() => auditState.reset());

  it("streams every finding the server reports while the audit runs, selected", () => {
    auditState.handleStarted(auditEvent({ total: 3 }));
    auditState.handleProgress(
      auditEvent({
        done: 1,
        results: [
          auditResult({ item_id: 1, status: "server_missing" }),
          auditResult({ item_id: 2, art_type: "background", hamming: 7 }),
        ],
        results_found: 2,
      }),
    );

    expect(auditState.items).toEqual([
      expect.objectContaining({ item_id: 1, selected: true }),
      expect.objectContaining({ item_id: 2, selected: true }),
    ]);
    expect(auditState.found).toBe(2);
  });

  it("stops counting results as selected once fixed", () => {
    auditState.handleCompleted(
      auditEvent({
        results: [
          auditResult({ item_id: 1, hamming: 7 }),
          auditResult({ item_id: 2, hamming: 7, refreshed: true }),
        ],
      }),
    );

    expect(auditState.items.map((result) => result.selected)).toEqual([true, false]);
    expect(auditState.selectedItems.map((result) => result.item_id)).toEqual([1]);
  });

  it("never selects a finding a fix cannot act on", () => {
    auditState.handleCompleted(
      auditEvent({
        results: [
          auditResult({ item_id: 1, server_id: null, status: "local_missing" }),
          auditResult({ item_id: 2, kind: "theme", art_type: "theme", status: "theme_unknown" }),
          auditResult({ item_id: 3, kind: "theme", art_type: "theme", server_item_id: "s3" }),
        ],
      }),
    );

    expect(auditState.items.map((result) => result.selected)).toEqual([false, false, true]);
    expect(auditState.selectedItems.map((result) => result.item_id)).toEqual([3]);
  });

  it("applies same-length terminal snapshot patches", () => {
    auditState.handleCompleted(auditEvent({ results: [auditResult({ hamming: 5 })] }));
    auditState.handleCompleted(
      auditEvent({ results: [auditResult({ hamming: 5, refreshed: true })] }),
    );

    expect(auditState.items[0]?.refreshed).toBe(true);
  });

  it("tracks whether the audit has run in this session", () => {
    expect(auditState.hasRun).toBe(false);

    auditState.handleStarted(auditEvent({ total: 1 }));
    expect(auditState.hasRun).toBe(true);

    auditState.reset();
    expect(auditState.hasRun).toBe(false);
  });
});
