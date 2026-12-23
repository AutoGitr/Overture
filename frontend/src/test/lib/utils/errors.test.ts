import { describe, expect, it } from "vitest";
import { ApiError } from "../../../lib/rest/transport";
import { errorMessage } from "../../../lib/utils/errors";

describe("errorMessage", () => {
  it("shows an API error's message", () => {
    expect(errorMessage(new ApiError("Plex is unreachable", 503), "fallback")).toBe(
      "Plex is unreachable",
    );
  });

  it("uses Error messages and strings", () => {
    expect(errorMessage(new Error("Disk full"), "fallback")).toBe("Disk full");
    expect(errorMessage("Disk full", "fallback")).toBe("Disk full");
  });

  it("falls back for empty or unknown errors", () => {
    expect(errorMessage("", "fallback")).toBe("fallback");
    expect(errorMessage({ detail: "hidden" }, "fallback")).toBe("fallback");
  });
});
