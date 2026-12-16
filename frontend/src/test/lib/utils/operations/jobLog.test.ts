import { describe, expect, it } from "vitest";
import { logEntryTime } from "../../../../lib/utils/operations/jobLog";
import { logEntry } from "../../../helpers/fixtures";

describe("logEntryTime", () => {
  it("shows the time of day the entry was written, to the second", () => {
    const at = "2026-01-02T07:05:09Z";

    expect(logEntryTime(logEntry("Added", "Alien", "new library item", at))).toMatch(/^0?7.05.09$/);
  });
});
