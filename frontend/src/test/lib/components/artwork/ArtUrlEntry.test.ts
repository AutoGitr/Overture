import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import ArtUrlEntry from "../../../../lib/components/artwork/ArtUrlEntry.svelte";

it("is cancelled by Escape or its button, and by nothing else typed", async () => {
  const oncancel = vi.fn();
  render(ArtUrlEntry, { saving: false, onsave: vi.fn(), oncancel });
  const input = screen.getByLabelText("Image URL");
  expect(input).toHaveFocus();
  await fireEvent.keyDown(input, { key: "a" });
  expect(oncancel).not.toHaveBeenCalled();
  await fireEvent.keyDown(input, { key: "Escape" });
  await fireEvent.click(screen.getByRole("button", { name: "Cancel URL entry" }));
  expect(oncancel).toHaveBeenCalledTimes(2);
});
