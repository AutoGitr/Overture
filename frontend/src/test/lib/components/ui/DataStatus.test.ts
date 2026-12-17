import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import DataStatus from "../../../../lib/components/ui/DataStatus.svelte";
import { ApiError } from "../../../../lib/rest/transport";

describe("DataStatus", () => {
  it("shows nothing while loading, then failures with stale data and a retry", async () => {
    vi.useFakeTimers();
    try {
      const onretry = vi.fn();
      const view = render(DataStatus, { label: "library", loading: true, onretry });
      await vi.advanceTimersByTimeAsync(1000);
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      await view.rerender({
        label: "library",
        loading: false,
        error: new ApiError("Unavailable", 503),
        onretry,
      });
      expect(screen.getByRole("alert")).toHaveTextContent("Data is unavailable.");
      expect(screen.getByRole("alert")).toHaveTextContent("Unavailable");
      await fireEvent.click(screen.getByRole("button", { name: "Retry library" }));
      expect(onretry).toHaveBeenCalledOnce();
      await view.rerender({
        label: "library",
        hasData: true,
        error: new ApiError("Unavailable", 503),
        onretry,
      });
      expect(screen.getByRole("alert")).toHaveTextContent("Showing last loaded data.");
      await view.rerender({ label: "library", hasData: true, error: null, onretry });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("sends no second retry while one is on its way", async () => {
    const onretry = vi.fn();
    render(DataStatus, { label: "library", loading: true, error: new Error("Failed"), onretry });
    await fireEvent.click(screen.getByRole("button", { name: "Retry library" }));
    expect(onretry).not.toHaveBeenCalled();
  });
});
