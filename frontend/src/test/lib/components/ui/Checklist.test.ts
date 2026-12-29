import { fireEvent, render, screen, within } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import Checklist from "../../../../lib/components/ui/Checklist.svelte";

const options = [
  { value: "1", label: "Films", group: "Movies" },
  { value: "2", label: "Series", group: "Shows" },
];

describe("Checklist", () => {
  it("lists options under their group and toggles one among the chosen", async () => {
    const onchange = vi.fn();
    const { rerender } = render(Checklist, {
      label: "Libraries",
      options,
      selected: ["1"],
      onchange,
    });

    const shows = screen.getByRole("group", { name: "Shows" });
    expect(screen.getByRole("checkbox", { name: "Films" })).toBeChecked();
    await fireEvent.click(within(shows).getByRole("checkbox", { name: "Series" }));
    expect(onchange).toHaveBeenLastCalledWith(["1", "2"]);

    await rerender({ selected: ["1", "2"] });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Films" }));
    expect(onchange).toHaveBeenLastCalledWith(["2"]);
  });

  it("chooses every option beside what it does not offer, and clears both", async () => {
    const onchange = vi.fn();
    const { rerender } = render(Checklist, {
      label: "Libraries",
      options,
      selected: ["hidden"],
      onchange,
    });
    const all = screen.getByRole("checkbox", { name: "Select all libraries" });
    expect(all).toBePartiallyChecked();
    await fireEvent.click(all);
    expect(onchange).toHaveBeenLastCalledWith(["hidden", "1", "2"]);

    await rerender({ selected: ["hidden", "1", "2"] });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Deselect all libraries" }));
    expect(onchange).toHaveBeenLastCalledWith([]);

    await rerender({ options: [] });
    expect(screen.getByRole("checkbox", { name: "Select all libraries" })).toBeDisabled();
  });
});
