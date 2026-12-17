import { afterEach, describe, expect, it, vi } from "vitest";
import {
  formatDuration,
  formatInstant,
  formatTimeOfDay,
  today,
  formatBytes,
} from "../../../lib/utils/popupFormat";

// Tests run with the browser's clock in UTC (vite.config.ts).
describe("formatInstant", () => {
  it("shows a moment on the browser's clock", () => {
    expect(formatInstant("2026-12-03T12:02:00Z")).toMatch(/12.02/);
  });
});

describe("formatTimeOfDay", () => {
  it("shows the time of day to the second on the browser's clock", () => {
    expect(formatTimeOfDay("2026-01-02T07:05:09Z")).toMatch(/^07.05.09$/);
  });
});

describe("today", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("is the browser's date", () => {
    vi.useFakeTimers({ now: new Date(2026, 11, 31, 23, 30) });
    expect(today()).toBe("2026-12-31");
  });
});

describe("formatDuration", () => {
  it("scales the unit to the length", () => {
    expect(formatDuration(0.25)).toBe("250ms");
    expect(formatDuration(0)).toBe("0s");
    expect(formatDuration(4.53)).toBe("4.5s");
    expect(formatDuration(42)).toBe("42s");
    expect(formatDuration(123.9)).toBe("2m 3s");
    expect(formatDuration(3723)).toBe("1h 2m 3s");
  });

  it("moves a length that rounds to a unit's end into the next unit", () => {
    expect(formatDuration(0.9996)).toBe("1s");
    expect(formatDuration(59.96)).toBe("1m 0s");
  });

  it("leaves unknown and invalid lengths blank", () => {
    expect(formatDuration(null)).toBe("");
    expect(formatDuration(undefined)).toBe("");
    expect(formatDuration(NaN)).toBe("");
    expect(formatDuration(-1)).toBe("");
  });
});

describe("formatBytes", () => {
  it("scales the unit to the size", () => {
    expect(formatBytes(1023)).toBe("1023 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 ** 2)).toBe("5.00 MB");
    expect(formatBytes(2.5 * 1024 ** 3)).toBe("2.50 GB");
  });
});
