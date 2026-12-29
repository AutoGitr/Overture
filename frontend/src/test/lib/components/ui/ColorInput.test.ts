import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it } from "vitest";
import ColorInput from "../../../../lib/components/ui/ColorInput.svelte";

describe("ColorInput", () => {
  function setup(disabled = false) {
    render(ColorInput, { value: "#6366f1", id: "accent", label: "Accent color", disabled });
    return {
      text: screen.getByLabelText("Accent color hex value"),
      picker: screen.getByLabelText("Accent color picker"),
    };
  }

  it("shows the colour picked in the text field", async () => {
    const { text, picker } = setup();
    await fireEvent.input(picker, { target: { value: "#10b981" } });
    expect(text).toHaveValue("#10b981");
  });

  it.each([
    ["#f05", "#ff0055"],
    ["123456", "#123456"],
    ["red", "#6366f1"],
  ])("takes %s as %s when the field is left", async (typed, colour) => {
    const { text, picker } = setup();
    await fireEvent.change(text, { target: { value: typed } });
    expect(text).toHaveValue(colour);
    expect(picker).toHaveValue(colour);
  });

  it("disables both fields", () => {
    const { text, picker } = setup(true);
    expect(text).toBeDisabled();
    expect(picker).toBeDisabled();
  });
});
