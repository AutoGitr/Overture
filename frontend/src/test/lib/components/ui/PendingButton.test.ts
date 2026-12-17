import { render, screen } from "@testing-library/svelte";
import { createRawSnippet, tick } from "svelte";
import { expect, it, vi } from "vitest";
import PendingButton from "../../../../lib/components/ui/PendingButton.svelte";
import { SETTLE_DELAY_MS } from "../../../../lib/utils/delayedFlag.svelte";

const children = createRawSnippet(() => ({ render: () => "<span>Save</span>" }));

it("is busy at once, and names the wait only once it is noticeable", async () => {
  vi.useFakeTimers();
  const { rerender } = render(PendingButton, {
    pending: true,
    pendingLabel: "Saving...",
    children,
  });
  const button = screen.getByRole("button", { name: "Save" });
  expect(button).toBeDisabled();
  vi.advanceTimersByTime(SETTLE_DELAY_MS);
  await tick();
  expect(button).toHaveTextContent("Saving...");
  await rerender({ pendingLabel: undefined });
  expect(button).toHaveTextContent("Save");
  vi.useRealTimers();
});
