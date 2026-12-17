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

  async function openField(props: Record<string, unknown> = {}) {
    const view = render(ValueCombobox, { value: "", options, label: "Tag", ...props });
    const input = screen.getByRole("combobox", { name: "Tag" });
    await fireEvent.focus(input);
    return { input, view };
  }

  it("leaves Enter to the form while nothing is highlighted", async () => {
    const { input } = await openField();

    expect(await fireEvent.keyDown(input, { key: "Enter" })).toBe(true);
  });

  it("closes on Escape, then leaves Escape to whatever holds the field", async () => {
    const { input } = await openField();

    expect(await fireEvent.keyDown(input, { key: "Escape" })).toBe(false);
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(await fireEvent.keyDown(input, { key: "Escape" })).toBe(true);
  });

  it("opens again on an arrow key", async () => {
    const { input } = await openField();
    await fireEvent.keyDown(input, { key: "Escape" });

    await fireEvent.keyDown(input, { key: "ArrowDown" });

    expect(input).toHaveAttribute(
      "aria-activedescendant",
      screen.getByRole("option", { name: "Alpha" }).id,
    );
  });

  it("highlights nothing when no option matches what was typed", async () => {
    const { input } = await openField();
    await fireEvent.input(input, { target: { value: "zzz" } });

    await fireEvent.keyDown(input, { key: "ArrowDown" });

    expect(screen.queryByRole("listbox")).toBeNull();
    expect(input).not.toHaveAttribute("aria-activedescendant");
  });

  it("chooses nothing when the highlighted option is gone", async () => {
    const { input, view } = await openField();
    await fireEvent.keyDown(input, { key: "ArrowUp" });
    await view.rerender({ options: options.slice(0, 1) });

    await fireEvent.keyDown(input, { key: "Enter" });

    expect(input).toHaveValue("");
  });

  it("shows a strict field as unlisted again when what was typed names no option", async () => {
    const { input } = await openField({ strict: true, unlisted: "Any tag" });
    await fireEvent.input(input, { target: { value: "zzz" } });

    await fireEvent.blur(input);

    expect(input).toHaveValue("Any tag");
  });
});
