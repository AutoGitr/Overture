import { beforeEach, describe, expect, it } from "vitest";
import { auditEvent, auditResult as fixtureResult } from "../../helpers/fixtures";
import type { AuditResult } from "../../../generated/ws";
import { auditRowKey, auditState } from "../../../lib/stores/auditState.svelte";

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

function themeRow(overrides: Partial<AuditResult> = {}): AuditResult {
  return auditResult({
    kind: "theme",
    art_type: "theme",
    server_id: 1,
    server_item_id: "server-1",
    theme_id: "theme-1",
    status: "theme_mismatch",
    ...overrides,
  });
}

describe("auditRowKey", () => {
  it("keys art rows by item, season, art type and server", () => {
    expect(auditRowKey(auditResult({ server_id: 1, season_id: 2 }))).toBe("art:1:2:poster:1");
    expect(auditRowKey(auditResult({ server_id: 1 }))).toBe("art:1::poster:1");
    expect(auditRowKey(auditResult({ server_id: 2 }))).toBe("art:1::poster:2");
  });

  it("keys theme rows by item, server item, server theme and server", () => {
    expect(auditRowKey(themeRow())).toBe("theme:1:server-1:theme-1:1");
    expect(auditRowKey(themeRow({ server_item_id: null, theme_id: null }))).toBe("theme:1:::1");
  });

  it("keys collection rows before theme rows so collection themes align with backend keys", () => {
    expect(auditRowKey(themeRow({ item_id: null, collection_id: 4 }))).toBe("collection:4:theme:1");
  });

  it("groups findings by the server they are about, and tells rows about none apart", () => {
    const missingFile = auditResult({ item_id: 1, server_id: null, status: "local_missing" });
    auditState.handleCompleted(
      auditEvent({ results: [missingFile, auditResult({ item_id: 2, server_id: 1 })] }),
    );

    expect(auditState.groups.filter((group) => group.key.startsWith("server:"))).toMatchObject([
      { key: "server:1", count: 1 },
    ]);
    expect(auditRowKey(missingFile)).toBe("art:1::poster:");
  });

  it("forgets the fix outcome only of the rows being fixed again", () => {
    const rows = [1, 2].map((item_id) => auditResult({ item_id, refresh_error: "Refused" }));
    auditState.handleCompleted(auditEvent({ results: rows }));

    auditState.clearRefreshErrors(new Set([auditRowKey(rows[0]!)]));

    expect(auditState.items.map((row) => row.refresh_error)).toEqual([null, "Refused"]);
  });
});
