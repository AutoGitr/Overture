import { fireEvent, render, screen } from "@testing-library/svelte";
import { tick } from "svelte";
import { expect, it, vi } from "vitest";
import Notice from "../../../../lib/components/ui/Notice.svelte";
import { SETTLE_DELAY_MS } from "../../../../lib/utils/delayedFlag.svelte";

const notice = { tone: "info", message: "A set came from a preset." } as const;

it("runs its action once at a time, saying so only when it takes long", async () => {
  vi.useFakeTimers();
  const run = vi.fn();
  const action = { label: "Take changes", run, pending: true };
  const { rerender } = render(Notice, { ...notice, action });
  const button = screen.getByRole("button", { name: "Take changes" });
  await fireEvent.click(button);
  expect(run).not.toHaveBeenCalled();
  expect(button).toBeEnabled();

  vi.advanceTimersByTime(SETTLE_DELAY_MS);
  await tick();
  expect(button).toBeDisabled();
  expect(button).toHaveTextContent("Take changes");
  await rerender({ ...notice, action: { ...action, pendingLabel: "Taking..." } });
  expect(button).toHaveTextContent("Taking...");
  vi.useRealTimers();
});
