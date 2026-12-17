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
    onclose: vi.fn(),
  });
  return { onchoose, view, list: screen.getByRole("listbox") };
}

afterEach(() => vi.restoreAllMocks());

describe("Listbox", () => {
  it("scrolls just far enough to show the highlighted option", async () => {
    // Options 20px tall in a list with room for one and a half.
    vi.spyOn(HTMLElement.prototype, "offsetTop", "get").mockImplementation(function (
      this: HTMLElement,
    ) {
      return Number(this.id.split("-", 2)[1]) * 20;
    });
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(20);
    vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(30);
    const { view, list } = renderList();

    await view.rerender({ active: 2 });
    expect(list.scrollTop).toBe(30);
    await view.rerender({ active: 1 });
    expect(list.scrollTop).toBe(20);
    // The list can get shorter before what it highlights follows.
    await view.rerender({ active: 9 });
    expect(list.scrollTop).toBe(20);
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
