import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi, afterEach } from "vitest";
import Select from "../../../../lib/components/ui/Select.svelte";

const OPTIONS = [
  { value: "first", label: "First", group: "Primary", detail: "10" },
  { value: "locked", label: "Locked", group: "Primary", disabled: true },
  { value: "last", label: "Last", group: "Secondary" },
] as const;

describe("Select", () => {
  afterEach(() => vi.useRealTimers());

  it("opens its listbox with groups and details, skips disabled options, and closes on outside press", async () => {
    render(Select, { label: "Choice", value: "first", options: OPTIONS });

    const trigger = screen.getByRole("combobox", { name: "Choice" });
    expect(trigger).toHaveTextContent("First");

    await fireEvent.keyDown(trigger, { key: "ArrowDown" });
    expect(screen.getByText("Primary")).toBeInTheDocument();
    expect(screen.getByText("Secondary")).toBeInTheDocument();
    expect(screen.getByText("10")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Locked" })).toHaveAttribute("aria-disabled", "true");

    // ArrowDown from First skips disabled Locked and lands on Last.
    await fireEvent.keyDown(trigger, { key: "ArrowDown" });
    await fireEvent.keyDown(trigger, { key: "Enter" });
    expect(trigger).toHaveTextContent("Last");
    expect(screen.queryByRole("listbox")).toBeNull();

    // Home, End and Escape navigate and dismiss without changing the value.
    await fireEvent.click(trigger);
    await fireEvent.keyDown(trigger, { key: "Home" });
    await fireEvent.keyDown(trigger, { key: "End" });
    await fireEvent.keyDown(trigger, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();

    await fireEvent.click(trigger);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    await fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("toggles each option it is bound to several of, staying open", async () => {
    render(Select, { label: "Choice", values: [], placeholder: "None", options: OPTIONS });

    const trigger = screen.getByRole("combobox", { name: "Choice" });
    expect(trigger).toHaveTextContent("None");
    await fireEvent.click(trigger);
    expect(screen.getByRole("listbox")).toHaveAttribute("aria-multiselectable", "true");
    await fireEvent.click(screen.getByRole("option", { name: /^First/ }));
    expect(trigger).toHaveTextContent("First");
    await fireEvent.keyDown(trigger, { key: "End" });
    await fireEvent.keyDown(trigger, { key: "Enter" });
    expect(trigger).toHaveTextContent("2 selected");
    expect(screen.getByRole("option", { name: "Last" })).toHaveAttribute("aria-selected", "true");

    // Choosing a chosen one again leaves it out.
    await fireEvent.click(screen.getByRole("option", { name: /^First/ }));
    expect(trigger).toHaveTextContent("Last");
    expect(screen.getByRole("listbox")).toBeInTheDocument();
  });

  it("shows its placeholder for a value no option holds", () => {
    render(Select, {
      label: "Choice",
      value: null,
      placeholder: "Choose one",
      options: OPTIONS,
    });

    expect(screen.getByRole("combobox", { name: "Choice" })).toHaveTextContent("Choose one");
  });

  it("jumps to the enabled option a typed letter starts", async () => {
    render(Select, { label: "Choice", value: "first", options: OPTIONS });

    const trigger = screen.getByRole("combobox", { name: "Choice" });
    // Locked starts with L too, but is disabled.
    await fireEvent.keyDown(trigger, { key: "l" });
    expect(trigger).toHaveAttribute(
      "aria-activedescendant",
      screen.getByRole("option", { name: "Last" }).id,
    );
    await fireEvent.keyDown(trigger, { key: "Enter" });
    expect(trigger).toHaveTextContent("Last");
  });

  it("stays closed while disabled", async () => {
    render(Select, {
      label: "Choice",
      value: "first",
      disabled: true,
      options: OPTIONS,
    });

    const trigger = screen.getByRole("combobox", { name: "Choice" });
    expect(trigger).toBeDisabled();
    await fireEvent.keyDown(trigger, { key: "ArrowDown" });
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("positions popover listboxes within the viewport and closes on outside scroll or Tab", async () => {
    const showPopover = vi.fn();
    Object.defineProperty(HTMLUListElement.prototype, "showPopover", {
      configurable: true,
      value: showPopover,
    });
    Object.defineProperties(document.documentElement, {
      clientWidth: {
        configurable: true,
        value: 800,
      },
      clientHeight: {
        configurable: true,
        value: 600,
      },
    });

    try {
      render(Select, {
        label: "Choice",
        value: "first",
        options: OPTIONS,
      });
      const trigger = screen.getByRole("combobox", { name: "Choice" });

      // Near the top of the screen: opens below, stays open on internal scroll, closes on Tab.
      vi.spyOn(trigger, "getBoundingClientRect").mockReturnValue(new DOMRect(40, 20, 160, 36));
      await fireEvent.keyDown(trigger, { key: "ArrowUp" });
      const below = screen.getByRole("listbox");
      expect(showPopover).toHaveBeenCalledTimes(1);
      expect(below.style.top).toBe("58px");
      await fireEvent.scroll(below);
      expect(screen.getByRole("listbox")).toBeInTheDocument();
      await fireEvent.keyDown(trigger, { key: "Tab" });
      expect(screen.queryByRole("listbox")).toBeNull();

      // Near the bottom of the screen: flips above, tracks ancestor scroll, and closes off-screen.
      const rectSpy = vi
        .spyOn(trigger, "getBoundingClientRect")
        .mockReturnValue(new DOMRect(40, 560, 160, 36));
      await fireEvent.click(trigger);
      const above = screen.getByRole("listbox");
      expect(above.style.bottom).toBe("42px");
      await fireEvent.keyDown(screen.getByRole("option", { name: "Last" }), { key: "Enter" });
      expect(screen.queryByRole("listbox")).toBeNull();

      await fireEvent.click(trigger);
      rectSpy.mockReturnValue(new DOMRect(40, 120, 160, 36));
      await fireEvent.scroll(document.body);
      expect(screen.getByRole("listbox").style.top).toBe("158px");

      rectSpy.mockReturnValue(new DOMRect(40, -60, 160, 36));
      await fireEvent.scroll(document.body);
      expect(screen.queryByRole("listbox")).toBeNull();
    } finally {
      Reflect.deleteProperty(HTMLUListElement.prototype, "showPopover");
    }
  });

  const active = () => {
    const id = screen.getByRole("combobox").getAttribute("aria-activedescendant");
    return id === null ? null : document.getElementById(id)?.textContent;
  };

  it("starts from the last option on ArrowUp while none is chosen", async () => {
    render(Select, { label: "Choice", value: null, options: OPTIONS });
    await fireEvent.keyDown(screen.getByRole("combobox"), { key: "ArrowUp" });
    expect(active()).toContain("Last");
  });

  it("searches for what is typed within half a second, spaces included", async () => {
    vi.useFakeTimers();
    const titles = ["The Wire", "The West Wing", "Twin Peaks"];
    render(Select, {
      label: "Show",
      value: null,
      options: titles.map((title) => ({ value: title, label: title })),
    });
    const trigger = screen.getByRole("combobox");
    for (const key of "the we") await fireEvent.keyDown(trigger, { key });
    expect(active()).toContain("The West Wing");
    // Nothing starts with "the we!", so the highlight stays.
    await fireEvent.keyDown(trigger, { key: "!" });
    expect(active()).toContain("The West Wing");

    vi.advanceTimersByTime(500);
    await fireEvent.keyDown(trigger, { key: "t" });
    expect(active()).toContain("Twin Peaks");
  });

  it("leaves the page its keys while closed", async () => {
    render(Select, { label: "Choice", value: "first", options: OPTIONS });
    const trigger = screen.getByRole("combobox");
    for (const init of [
      { key: "Home" },
      { key: "End" },
      { key: "Enter" },
      { key: "Escape" },
      { key: "a", ctrlKey: true },
      { key: "F5" },
    ]) {
      expect(await fireEvent.keyDown(trigger, init)).toBe(true);
    }
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("opens and closes with Space, Enter and the button itself", async () => {
    const locked = OPTIONS.map((option) => ({ ...option, disabled: true }));
    render(Select, { label: "Choice", value: null, options: locked });
    const trigger = screen.getByRole("combobox");
    await fireEvent.keyDown(trigger, { key: " " });
    const list = screen.getByRole("listbox");
    await fireEvent.pointerDown(list);
    expect(list).toBeInTheDocument();
    // With nothing to choose, Enter only closes it.
    await fireEvent.keyDown(trigger, { key: "Enter" });
    expect(screen.queryByRole("listbox")).toBeNull();

    await fireEvent.click(trigger);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    await fireEvent.click(trigger);
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("does not choose an option that has become disabled while highlighted", async () => {
    const view = render(Select, { label: "Choice", value: null, options: OPTIONS });
    const trigger = screen.getByRole("combobox");
    await fireEvent.keyDown(trigger, { key: "ArrowDown" });
    await view.rerender({ options: OPTIONS.map((option) => ({ ...option, disabled: true })) });
    await fireEvent.keyDown(trigger, { key: "Enter" });
    expect(trigger).not.toHaveTextContent("First");
  });

  it("drops its highlight when the options shrink past it", async () => {
    const view = render(Select, { label: "Choice", value: "last", options: OPTIONS });
    await fireEvent.click(screen.getByRole("combobox"));
    await view.rerender({ value: null, options: OPTIONS.slice(0, 1) });
    expect(active()).toBeNull();
  });
});
