import { fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import Listbox from "../../../../lib/components/ui/Listbox.svelte";

const items = ["Alpha", "Beta", "Gamma"].map((label) => ({
  key: label,
  label,
  selected: false,
  disabled: label === "Beta",
}));

function renderList() {
  const onchoose = vi.fn();
  const view = render(Listbox, {
    id: "values",
    label: "Values",
    items,
    active: -1,
    onchoose,
  });
  return { onchoose, view, list: screen.getByRole("listbox") };
}

afterEach(() => vi.restoreAllMocks());

describe("Listbox", () => {
  it("scrolls to the highlighted option", async () => {
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    const { view } = renderList();
    expect(scrolled).not.toHaveBeenCalled();

    await view.rerender({ active: 2 });
    expect(scrolled.mock.contexts).toEqual([screen.getByRole("option", { name: "Gamma" })]);
    // The list can get shorter before what it highlights follows.
    await view.rerender({ active: 9 });
    expect(scrolled).toHaveBeenCalledOnce();
  });

  it("chooses an option by click, Enter or Space, and by no other key", async () => {
    const { onchoose } = renderList();
    const option = screen.getByRole("option", { name: "Gamma" });

    await fireEvent.click(option);
    await fireEvent.keyDown(option, { key: "Enter" });
    await fireEvent.keyDown(option, { key: " " });
    await fireEvent.keyDown(option, { key: "x" });

    expect(onchoose.mock.calls).toEqual([[2], [2], [2]]);
  });

  it("never chooses a disabled option", async () => {
    const { onchoose } = renderList();
    const option = screen.getByRole("option", { name: "Beta" });

    await fireEvent.click(option);
    await fireEvent.keyDown(option, { key: "Enter" });

    expect(onchoose).not.toHaveBeenCalled();
  });
});
