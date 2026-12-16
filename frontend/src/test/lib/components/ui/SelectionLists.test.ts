import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { appSettings } from "../../../helpers/fixtures";
import CheckboxList from "../../../../lib/components/ui/CheckboxList.svelte";
import CollectionChecklist from "../../../../lib/components/operations/CollectionChecklist.svelte";
import LibraryChecklist from "../../../../lib/components/operations/LibraryChecklist.svelte";
import LibraryOptions from "../../../../lib/components/ui/LibraryOptions.svelte";
import { chooseEveryCollection } from "../../../../lib/utils/popupSelection";

describe("selection lists", () => {
  it("updates checkbox membership when selection props change", async () => {
    const ontoggle = vi.fn();
    const { rerender } = render(CheckboxList, {
      options: [
        { value: "first", label: "First" },
        { value: "second", label: "Second" },
      ],
      selected: ["first"],
      ontoggle,
    });
    expect(screen.getByRole("checkbox", { name: "First" })).toBeChecked();
    await rerender({ selected: ["second"] });
    expect(screen.getByRole("checkbox", { name: "First" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Second" })).toBeChecked();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Second" }));
    expect(ontoggle).toHaveBeenCalledWith("second");
  });

  it("updates libraries and select-all when the selected IDs change", async () => {
    settingsState.load(appSettings());
    const { rerender } = render(LibraryChecklist, {
      libraries: [
        { id: "movies", title: "Films", server_id: 1 },
        { id: "shows", title: "Series", server_id: 1 },
      ],
      selectedIds: ["movies"],
      ontoggle: vi.fn(),
      ontoggleall: vi.fn(),
    });
    expect(screen.getByRole("checkbox", { name: "Films" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select all libraries" })).not.toBeChecked();
    await rerender({ selectedIds: ["shows"] });
    expect(screen.getByRole("checkbox", { name: "Films" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Series" })).toBeChecked();
    await rerender({ selectedIds: ["movies", "shows"] });
    expect(screen.getByRole("checkbox", { name: "Deselect all libraries" })).toBeChecked();
  });
  it("offers to choose every library wherever libraries are chosen", async () => {
    settingsState.load(appSettings());
    const ontoggleall = vi.fn();
    const libraries = [
      { id: "movies", title: "Films", server_id: 1 },
      { id: "shows", title: "Series", server_id: 1 },
    ];
    const { rerender } = render(LibraryOptions, {
      libraries,
      selected: [],
      ontoggle: vi.fn(),
      ontoggleall,
    });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    expect(ontoggleall).toHaveBeenLastCalledWith(true);
    await rerender({ selected: ["movies", "shows"] });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Deselect all libraries" }));
    expect(ontoggleall).toHaveBeenLastCalledWith(false);
  });
  it("chooses collections apart from libraries, every collection including every group", async () => {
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
});
