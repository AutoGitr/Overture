import { fireEvent, screen } from "@testing-library/svelte";
import type { ComponentProps } from "svelte";
import { describe, expect, it, vi } from "vitest";
import CollectionGroupMembers from "../../../../lib/components/collections/CollectionGroupMembers.svelte";
import { collection } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

const candidates = [
  collection({ id: 2, title: "Alien", collection_group: "Franchises" }),
  collection({ id: 3, title: "Aliens Prequels", collection_group: "Franchises" }),
  collection({ id: 4, title: "Dune", collection_group: "Books" }),
];

/** Show a group with nothing in it yet, whose candidates are those of other groups. */
function show(props: Partial<ComponentProps<typeof CollectionGroupMembers>>) {
  renderWithQueryClient(CollectionGroupMembers, {
    members: [],
    set: false,
    candidates,
    busy: false,
    onadd: vi.fn(async () => []),
    ...props,
  });
}

describe("CollectionGroupMembers", () => {
  it("adds the collections ticked from other groups at once", async () => {
    const onadd = vi.fn(async () => []);
    show({ onadd });

    expect(screen.getByRole("group", { name: "Franchises" })).toBeInTheDocument();
    await fireEvent.input(screen.getByRole("searchbox", { name: "Filter collections to add" }), {
      target: { value: "alien" },
    });
    expect(screen.queryByRole("checkbox", { name: "Dune" })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole("checkbox", { name: /Select all/i }));
    await fireEvent.click(screen.getByRole("button", { name: "Add 2 collections" }));

    expect(onadd).toHaveBeenCalledWith([2, 3]);
    expect(await screen.findByRole("button", { name: "Add collections" })).toBeDisabled();
  });

  it("clears every ticked collection, also those the filter hides", async () => {
    show({});

    await fireEvent.click(screen.getByRole("checkbox", { name: "Dune" }));
    await fireEvent.input(screen.getByRole("searchbox", { name: "Filter collections to add" }), {
      target: { value: "alien" },
    });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Select all/i }));
    expect(screen.getByRole("button", { name: "Add 3 collections" })).toBeEnabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: /Deselect all/i }));
    expect(screen.getByRole("button", { name: "Add collections" })).toBeDisabled();
  });

  it("offers nothing to add to a set, which makes its own collections", () => {
    show({ set: true });

    expect(
      screen.getByText("None yet: sync the group to create its collections."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Add collections" })).not.toBeInTheDocument();
  });

  it("lists collections in no group without a heading", () => {
    show({ candidates: [collection({ id: 5, title: "Loose", collection_group: null })] });
    expect(screen.getByRole("checkbox", { name: "Loose" })).toBeInTheDocument();
  });
});
