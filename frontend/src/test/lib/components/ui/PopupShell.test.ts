import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { describe, expect, it, vi } from "vitest";
import PopupShell from "../../../../lib/components/ui/PopupShell.svelte";

const children = createRawSnippet(() => ({ render: () => "<p>Dialog content</p>" }));

describe("PopupShell", () => {
  it("opens a named modal, focuses its close control, and restores the opener", async () => {
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    const view = render(PopupShell, { title: "Test dialog", children, onclose: vi.fn() });
    const dialog = screen.getByRole("dialog", { name: "Test dialog" });
    expect(dialog).toHaveAttribute("open");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByRole("button", { name: "Close popup" })).toHaveFocus();
    view.unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });

  it("offers Close, unless it is given its own actions", async () => {
    const onclose = vi.fn();
    const view = render(PopupShell, { title: "Test dialog", children, onclose });
    await fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onclose).toHaveBeenCalledOnce();

    const footer = createRawSnippet(() => ({ render: () => "<button>Save</button>" }));
    await view.rerender({ footer });
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  });

  it("handles cancellation through the owner", async () => {
    const onclose = vi.fn();
    render(PopupShell, { title: "Test dialog", children, onclose });
    const event = new Event("cancel", { cancelable: true });
    await fireEvent(screen.getByRole("dialog"), event);
    expect(event.defaultPrevented).toBe(true);
    expect(onclose).toHaveBeenCalledOnce();
  });

  it("closes on a backdrop click but not a drag out of the content", async () => {
    const onclose = vi.fn();
    render(PopupShell, { title: "Test dialog", children, onclose });
    const dialog = screen.getByRole("dialog");
    await fireEvent.pointerDown(screen.getByText("Dialog content"));
    await fireEvent.click(dialog);
    expect(onclose).not.toHaveBeenCalled();
    await fireEvent.pointerDown(dialog);
    await fireEvent.click(dialog);
    expect(onclose).toHaveBeenCalledOnce();
  });

  it("explains itself only when asked, and shows its info always", async () => {
    render(PopupShell, {
      title: "Test dialog",
      children,
      onclose: vi.fn(),
      info: createRawSnippet(() => ({ render: () => "<p>Always shown</p>" })),
      about: createRawSnippet(() => ({ render: () => "<p>What it is for</p>" })),
    });
    expect(screen.getByText("Always shown")).toBeInTheDocument();
    const help = screen.getByRole("button", { name: "What does this do?" });
    expect(screen.queryByText("What it is for")).toBeNull();

    await fireEvent.click(help);
    expect(screen.getByText("What it is for")).toBeInTheDocument();
    await fireEvent.click(help);
    expect(screen.queryByText("What it is for")).toBeNull();
  });

  it("restores no focus to an opener that is gone", () => {
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    const view = render(PopupShell, { title: "Test dialog", children, onclose: vi.fn() });
    opener.remove();

    view.unmount();

    expect(opener).not.toHaveFocus();
  });
});
