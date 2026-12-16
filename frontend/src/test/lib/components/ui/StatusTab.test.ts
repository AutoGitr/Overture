import Image from "@lucide/svelte/icons/image";
import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import StatusTab from "../../../../lib/components/ui/StatusTab.svelte";

const tab = { icon: Image, label: "Poster", clearLabel: "Clear poster" };

describe("StatusTab", () => {
  it("opens the section from its label and clears it from its icon", async () => {
    const props = { ...tab, status: "success" as const, onselect: vi.fn(), onclear: vi.fn() };
    render(StatusTab, { props: { ...props, focusable: true } });
    const posterTab = screen.getByRole("tab", { name: "Poster" });

    expect(posterTab).toHaveAttribute("aria-selected", "false");
    expect(posterTab).toHaveAttribute("tabindex", "0");
    expect(posterTab.querySelector(".status-icon")).toHaveAttribute("data-status", "success");
    await fireEvent.click(posterTab);
    expect(props.onselect).toHaveBeenCalledOnce();

    await fireEvent.click(screen.getByRole("button", { name: "Clear poster" }));
    expect(props.onclear).toHaveBeenCalledOnce();
    expect(props.onselect).toHaveBeenCalledOnce();
  });

  it("offers no clear button while there is nothing to clear", () => {
    render(StatusTab, { props: { ...tab, active: true, status: "danger", onselect: vi.fn() } });

    expect(screen.queryByRole("button", { name: "Clear poster" })).not.toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: "Poster" }).querySelector(".status-icon"),
    ).toHaveAttribute("data-status", "danger");
  });

  it("only names the panel shown when it has nothing to open, and holds clearing while busy", () => {
    const { container } = render(StatusTab, {
      props: { ...tab, active: true, status: null, onclear: vi.fn(), clearDisabled: true },
    });

    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Clear poster" })).toBeDisabled();
    expect(screen.getByRole("tab", { name: "Poster" })).toHaveAttribute("aria-selected", "true");
    expect(container.querySelector(".status-tab")).toHaveClass("active");
    expect(container.querySelector("[data-status]")).toBeNull();
  });
});
