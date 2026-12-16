import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it } from "vitest";
import ValueCombobox from "../../../../lib/components/ui/ValueCombobox.svelte";

const options = ["Alpha", "Beta", "Gamma"].map((label) => ({ value: label, label }));

describe("ValueCombobox", () => {
  it("highlights the last option on ArrowUp when none is highlighted", async () => {
    render(ValueCombobox, { value: "", options, label: "Tag" });
    const input = screen.getByRole("combobox", { name: "Tag" });
    await fireEvent.focus(input);

    await fireEvent.keyDown(input, { key: "ArrowUp" });

    expect(input).toHaveAttribute(
      "aria-activedescendant",
      screen.getByRole("option", { name: "Gamma" }).id,
    );
  });

  it("keeps focus in the field when the list itself is pressed, as on its scrollbar", async () => {
    render(ValueCombobox, { value: "", options, label: "Tag" });
    const input = screen.getByRole("combobox", { name: "Tag" });
    await fireEvent.focus(input);

    const unhandled = await fireEvent.pointerDown(screen.getByRole("listbox"));

    expect(unhandled).toBe(false);
  });

  it("names the held option again when it is chosen after typing", async () => {
    render(ValueCombobox, { value: "Alpha", options, label: "Tag", strict: true });
    const input = screen.getByRole("combobox", { name: "Tag" });
    await fireEvent.focus(input);
    await fireEvent.input(input, { target: { value: "Al" } });

    await fireEvent.keyDown(input, { key: "ArrowDown" });
    await fireEvent.keyDown(input, { key: "Enter" });

    expect(input).toHaveValue("Alpha");
  });
});
