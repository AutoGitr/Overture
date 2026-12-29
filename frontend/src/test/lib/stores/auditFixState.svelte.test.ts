import { beforeEach, describe, expect, it } from "vitest";
import { auditFixState } from "../../../lib/stores/auditFixState.svelte";
import { auditFixEvent } from "../../helpers/fixtures";

describe("auditFixState", () => {
  beforeEach(() => auditFixState.reset());

  it.each(["completed", "stopped", "failed"] as const)(
    "waits on no finding once the run %s",
    (end) => {
      auditFixState.markSubmitted([4]);
      auditFixState.apply(auditFixEvent("started", { total: 1 }));
      expect(auditFixState.pending).toEqual(new Set([4]));

      auditFixState.apply(auditFixEvent(end));

      expect(auditFixState.pending).toEqual(new Set());
      expect(auditFixState.running).toBe(false);
    },
  );
});
