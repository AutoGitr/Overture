import { beforeEach, describe, expect, it } from "vitest";
import { auditEvent, auditResult } from "../../helpers/fixtures";
import { auditState } from "../../../lib/stores/auditState.svelte";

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
          auditResult({ item_id: 4, kind: "theme", art_type: "theme", server_item_id: null }),
        ],
      }),
    );

    expect(auditState.items.map((result) => result.selected)).toEqual([false, false, true, false]);
    expect(auditState.selection(auditState.selectedItems)).toEqual({
      run_id: auditState.run_id,
      findings: [2],
    });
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
  });
});
