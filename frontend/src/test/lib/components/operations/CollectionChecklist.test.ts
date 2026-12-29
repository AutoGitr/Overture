import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import CollectionChecklist from "../../../../lib/components/operations/CollectionChecklist.svelte";
import { chooseEveryCollection } from "../../../../lib/utils/popupSelection";

describe("CollectionChecklist", () => {
  it("takes every collection as every group, so unticking one leaves the rest", async () => {
    const onchange = vi.fn();
    const { rerender } = render(CollectionChecklist, {
      groups: ["Sagas", "Studios"],
      collections: [],
      choice: chooseEveryCollection(true),
      onchange,
    });
    expect(screen.getByRole("checkbox", { name: "Sagas" })).toBeChecked();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Sagas" }));
    expect(onchange).toHaveBeenLastCalledWith({ all: false, groups: ["Studios"], ids: [] });
    await rerender({ choice: chooseEveryCollection(false) });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all collections" }));
    expect(onchange).toHaveBeenLastCalledWith(chooseEveryCollection(true));
  });

  it("offers single collections, chosen with their group or by themselves", async () => {
    const onchange = vi.fn();
    render(CollectionChecklist, {
      groups: ["Sagas", "Ungrouped"],
      choice: { all: false, groups: ["Sagas"], ids: [] },
      onchange,
      collections: [
        { id: 1, title: "Alien", group: "Sagas" },
        { id: 2, title: "Pixar", group: "Ungrouped" },
      ],
    });
    expect(screen.getByRole("checkbox", { name: "Alien" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Alien" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Pixar" }));
    expect(onchange).toHaveBeenCalledWith({ all: false, groups: ["Sagas"], ids: [2] });
  });

  it("clears single collections when everything is deselected", async () => {
    const onchange = vi.fn();
    const { rerender } = render(CollectionChecklist, {
      groups: ["Sagas"],
      choice: { all: false, groups: [], ids: [1] },
      onchange,
      collections: [{ id: 1, title: "Alien", group: "Sagas" }],
    });
    const all = screen.getByRole<HTMLInputElement>("checkbox", { name: "Select all collections" });
    expect(all).toBePartiallyChecked();
    await fireEvent.click(all);
    expect(onchange).toHaveBeenLastCalledWith(chooseEveryCollection(true));
    await rerender({ choice: chooseEveryCollection(true) });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Deselect all collections" }));
    expect(onchange).toHaveBeenLastCalledWith(chooseEveryCollection(false));
    await rerender({ choice: chooseEveryCollection(false) });
    expect(screen.getByRole("checkbox", { name: "Alien" })).not.toBeChecked();
  });

  it("chooses nothing until told, and finds a collection by its title", async () => {
    const onchange = vi.fn();
    render(CollectionChecklist, {
      groups: ["Films"],
      collections: [
        { id: 1, title: "Alien", group: "Films" },
        { id: 2, title: "Saga", group: "Films" },
      ],
      onchange,
    });
    expect(screen.getByRole("checkbox", { name: "Films" })).not.toBeChecked();
    await fireEvent.input(screen.getByLabelText("Filter collections"), {
      target: { value: "sag" },
    });
    expect(screen.queryByLabelText("Alien")).toBeNull();
    await fireEvent.click(screen.getByLabelText("Saga"));
    expect(onchange).toHaveBeenCalledWith({ all: false, groups: [], ids: [2] });
  });
});
