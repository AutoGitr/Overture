import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { describe, expect, it } from "vitest";
import MenuButton from "../../../../lib/components/ui/MenuButton.svelte";

function renderMenu() {
  render(MenuButton, {
    label: "Sort",
    title: "Sort",
    menuLabel: "Sort by",
    resetKey: "items",
    trigger: createRawSnippet(() => ({ render: () => "<span>Sort</span>" })),
    menu: createRawSnippet<[(refocus: boolean) => void]>(() => ({
      render: () => `<div>
        <button role="menuitemradio" aria-checked="false">Title</button>
        <button role="menuitemradio" aria-checked="true">Year</button>
        <button role="menuitemradio" aria-checked="false">Added</button>
      </div>`,
    })),
  });
  return screen.getByRole("button", { name: "Sort" });
}

const option = (name: string) => screen.getByRole("menuitemradio", { name });
const menu = () => screen.queryByRole("menu", { name: "Sort by" });

describe("MenuButton", () => {
  it("opens on the checked item and moves through the items by key", async () => {
    const button = renderMenu();
    await fireEvent.keyDown(button, { key: "ArrowDown" });
    expect(option("Year")).toHaveFocus();

    for (const [key, name] of [
      ["ArrowDown", "Added"],
      ["ArrowDown", "Title"],
      ["ArrowUp", "Added"],
      ["Home", "Title"],
      ["End", "Added"],
    ] as const) {
      await fireEvent.keyDown(menu()!, { key });
      expect(option(name)).toHaveFocus();
    }
  });

  it("leaves every other key alone", async () => {
    const button = renderMenu();
    expect(await fireEvent.keyDown(button, { key: "x" })).toBe(true);
    expect(menu()).toBeNull();

    await fireEvent.click(button);
    expect(await fireEvent.keyDown(menu()!, { key: "x" })).toBe(true);
    expect(menu()).toBeInTheDocument();
  });

  it("returns focus to the button on Escape, and lets Tab move on", async () => {
    const button = renderMenu();
    await fireEvent.click(button);
    await fireEvent.keyDown(menu()!, { key: "Escape" });
    expect(menu()).toBeNull();
    expect(button).toHaveFocus();

    await fireEvent.click(button);
    expect(await fireEvent.keyDown(menu()!, { key: "Tab" })).toBe(true);
    expect(menu()).toBeNull();
  });

  it("closes on a second click, and on a click outside but not inside", async () => {
    const button = renderMenu();
    await fireEvent.click(button);
    await fireEvent.click(button);
    expect(menu()).toBeNull();

    await fireEvent.click(button);
    await fireEvent.click(option("Title"));
    expect(menu()).toBeInTheDocument();
    await fireEvent.click(document.body);
    expect(menu()).toBeNull();
  });
});
