import { beforeEach, describe, expect, it } from "vitest";
import { auditFixState } from "../../../lib/stores/auditFixState.svelte";
import { auditFixEvent } from "../../helpers/fixtures";

describe("auditFixState", () => {
  beforeEach(() => auditFixState.reset());

  it.each(["handleCompleted", "handleStopped", "handleFailed"] as const)(
    "waits on no row once the run ends with %s",
    (end) => {
      auditFixState.markSubmitted(["art:1:poster:1"]);
      auditFixState.handleStarted(auditFixEvent({ total: 1 }));
      expect(auditFixState.pending).toEqual(new Set(["art:1:poster:1"]));

      auditFixState[end](auditFixEvent({ finished_at: "2026-01-01T00:00:00Z" }));

      expect(auditFixState.pending).toEqual(new Set());
      expect(auditFixState.running).toBe(false);
    },
  );
});
