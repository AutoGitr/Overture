import { expect, it } from "vitest";
import { formatInstant } from "../../../../lib/utils/popupFormat";
import {
  formatRunSummary,
  formatScheduleDate,
} from "../../../../lib/features/operations/schedules.svelte";

it("formats a scheduled date in the app's zone, or says there is none", () => {
  const at = "2026-03-01T12:00:00Z";

  expect(formatScheduleDate(at)).toBe(formatInstant(at));
  expect(formatScheduleDate(null)).toBe("Not scheduled");
});

it("summarises a schedule's last run", () => {
  expect(
    formatRunSummary({ duration_seconds: 41, counts: { queued: 12, failed: 1 }, failed: false }),
  ).toBe("41s, 12 queued, 1 failed");
  expect(formatRunSummary({ duration_seconds: 3, counts: {}, failed: true })).toBe(
    "Failed after 3s",
  );
  expect(formatRunSummary({ duration_seconds: null, counts: {}, failed: false })).toBe(
    "Nothing to do",
  );
});
