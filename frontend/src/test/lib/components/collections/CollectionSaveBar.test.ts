import { fireEvent, render, screen } from "@testing-library/svelte";
import { tick } from "svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConfigureEditor } from "../../../../lib/components/collections/CollectionConfigure.svelte";
import CollectionSaveBar from "../../../../lib/components/collections/CollectionSaveBar.svelte";

const editor = (busy: boolean) => ({ busy, blocker: null }) as unknown as ConfigureEditor;

describe("CollectionSaveBar", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it.each([
    ["Save", ["Saving...", "Save and Sync"]],
    ["Save and Sync", ["Save", "Saving..."]],
  ])("shows the save that runs on the button that started it (%s)", async (name, labels) => {
    const { rerender } = render(CollectionSaveBar, { editor: editor(false), formId: "form" });
    await fireEvent.click(screen.getByRole("button", { name }));

    await rerender({ editor: editor(true) });
    vi.advanceTimersByTime(5000);
    await tick();

    const buttons = screen.getAllByRole("button");
    expect(buttons.map((button) => button.textContent.trim())).toEqual(labels);
    for (const button of buttons) expect(button).toBeDisabled();
  });
});
