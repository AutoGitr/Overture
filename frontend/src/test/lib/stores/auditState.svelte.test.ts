import { beforeEach, describe, expect, it } from "vitest";
import { auditEvent, auditResult } from "../../helpers/fixtures";
import type { AuditResult } from "../../../generated/ws";
import { auditRowKey, auditState } from "../../../lib/stores/auditState.svelte";

describe("auditState", () => {
  beforeEach(() => auditState.reset());

  it("stops counting results as selected once fixed", () => {
    auditState.apply(
      auditEvent("progress", {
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
    auditState.apply(
      auditEvent("progress", {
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

  it("groups findings by the server they are about, and tells rows about none apart", () => {
    const missingFile = auditResult({ item_id: 1, server_id: null, status: "local_missing" });
    auditState.apply(
      auditEvent("progress", {
        results: [missingFile, auditResult({ item_id: 2, server_id: 1 })],
      }),
    );

    expect(auditState.groups.filter((group) => group.key.startsWith("server:"))).toMatchObject([
      { key: "server:1", count: 1 },
    ]);
    expect(auditRowKey(missingFile)).toBe("art:1::poster:");
  });

  it("forgets the fix outcome only of the rows being fixed again", () => {
    const rows = [1, 2].map((item_id) => auditResult({ item_id, refresh_error: "Refused" }));
    auditState.apply(auditEvent("progress", { results: rows }));

    auditState.clearRefreshErrors(new Set([auditRowKey(rows[0]!)]));

    expect(auditState.items.map((row) => row.refresh_error)).toEqual([null, "Refused"]);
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
});
