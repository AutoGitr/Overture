import Image from "@lucide/svelte/icons/image";
import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import PopupTabs from "../../../../lib/components/ui/PopupTabs.svelte";

const tabs = ["Art", "Themes", "Sync"].map((label) => ({
  id: label.toLowerCase(),
  label,
  icon: Image,
}));

describe("PopupTabs", () => {
  it("is one Tab stop whose arrow keys, Home and End choose the tab", async () => {
    const onselect = vi.fn();
    render(PopupTabs, { tabs, active: "art", label: "Operations", idPrefix: "ops", onselect });
    const art = screen.getByRole("tab", { name: "Art" });
    expect(art).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Themes" })).toHaveAttribute("tabindex", "-1");

    await fireEvent.keyDown(art, { key: "ArrowRight" });
    expect(screen.getByRole("tab", { name: "Themes" })).toHaveFocus();
    await fireEvent.keyDown(art, { key: "ArrowLeft" });
    await fireEvent.keyDown(art, { key: "End" });

    expect(onselect.mock.calls).toEqual([["themes"], ["sync"], ["sync"]]);
  });

  it("goes to the first tab on Home and stays for any other key", async () => {
    const onselect = vi.fn();
    render(PopupTabs, { tabs, active: "sync", label: "Operations", idPrefix: "ops", onselect });
    const sync = screen.getByRole("tab", { name: "Sync" });
    await fireEvent.keyDown(sync, { key: "Home" });
    await fireEvent.keyDown(sync, { key: "a" });
    expect(onselect.mock.calls).toEqual([["art"]]);
  });
});
