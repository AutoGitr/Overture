import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import DataStatus from "../../../../lib/components/ui/DataStatus.svelte";
import { ApiError } from "../../../../lib/rest/transport";

/** A query with nothing loaded, on its way or failed, except as *state* says. */
function query(state: { data?: unknown; error?: unknown; isFetching?: boolean } = {}) {
  return { data: undefined, error: null, isFetching: false, refetch: vi.fn(), ...state };
}

const unavailable = new ApiError("Unavailable", 503);

describe("DataStatus", () => {
  it("shows nothing while loading, then failures with stale data and a retry", async () => {
    vi.useFakeTimers();
    try {
      const view = render(DataStatus, { label: "library", query: query({ isFetching: true }) });
      await vi.advanceTimersByTimeAsync(1000);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      const failed = query({ error: unavailable });
      await view.rerender({ label: "library", query: failed });
      expect(screen.getByRole("alert")).toHaveTextContent("Data is unavailable.");
      expect(screen.getByRole("alert")).toHaveTextContent("Unavailable");
      await fireEvent.click(screen.getByRole("button", { name: "Retry library" }));
      expect(failed.refetch).toHaveBeenCalledOnce();
      await view.rerender({ label: "library", query: query({ data: [], error: unavailable }) });
      expect(screen.getByRole("alert")).toHaveTextContent("Showing last loaded data.");
      await view.rerender({ label: "library", query: query({ data: [] }) });
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("says data is shown when it came from elsewhere than the failed query", () => {
    render(DataStatus, { label: "item", query: query({ error: unavailable }), hasData: true });
    expect(screen.getByRole("alert")).toHaveTextContent("Showing last loaded data.");
  });

  it("reports the failure of any of its queries and retries them all", async () => {
    const loaded = query({ data: [] });
    const failed = query({ error: unavailable });
    render(DataStatus, { label: "libraries", query: [loaded, failed] });
    expect(screen.getByRole("alert")).toHaveTextContent("Data is unavailable.");
    await fireEvent.click(screen.getByRole("button", { name: "Retry libraries" }));
    expect(loaded.refetch).toHaveBeenCalledOnce();
    expect(failed.refetch).toHaveBeenCalledOnce();
  });

  it("sends no second retry while one is on its way", async () => {
    const retrying = query({ error: new Error("Failed"), isFetching: true });
    render(DataStatus, { label: "library", query: retrying });
    await fireEvent.click(screen.getByRole("button", { name: "Retry library" }));
    expect(retrying.refetch).not.toHaveBeenCalled();
  });
});
