import { fireEvent, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import CollectionGroupMembers from "../../../../lib/components/collections/CollectionGroupMembers.svelte";
import { collection } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

const candidates = [
  collection({ id: 2, title: "Alien", collection_group: "Franchises" }),
  collection({ id: 3, title: "Aliens Prequels", collection_group: "Franchises" }),
  collection({ id: 4, title: "Dune", collection_group: "Books" }),
];

describe("CollectionGroupMembers", () => {
  it("adds the collections ticked from other groups at once", async () => {
    const onadd = vi.fn(async () => []);
    renderWithQueryClient(CollectionGroupMembers, {
      members: [],
      set: false,
      candidates,
      busy: false,
      onadd,
    });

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
    renderWithQueryClient(CollectionGroupMembers, {
      members: [],
      set: false,
      candidates,
      busy: false,
      onadd: vi.fn(),
    });

    await fireEvent.click(screen.getByRole("checkbox", { name: "Dune" }));
    await fireEvent.input(screen.getByRole("searchbox", { name: "Filter collections to add" }), {
      target: { value: "alien" },
    });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Select all/i }));
    expect(screen.getByRole("button", { name: "Add 3 collections" })).toBeEnabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: /Deselect all/i }));
    expect(screen.getByRole("button", { name: "Add collections" })).toBeDisabled();
  });

  it("keeps the collections that failed to move ticked, to try again", async () => {
    const onadd = vi.fn(async () => [3]);
    renderWithQueryClient(CollectionGroupMembers, {
      members: [],
      set: false,
      candidates,
      busy: false,
      onadd,
    });

    await fireEvent.click(screen.getByRole("checkbox", { name: "Alien" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Aliens Prequels" }));
    await fireEvent.click(screen.getByRole("button", { name: "Add 2 collections" }));

    expect(await screen.findByRole("button", { name: "Add 1 collection" })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: "Aliens Prequels" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Alien" })).not.toBeChecked();
  });

  it("offers nothing to add to a set, which makes its own collections", () => {
    renderWithQueryClient(CollectionGroupMembers, {
      members: [],
      set: true,
      candidates,
      busy: false,
      onadd: vi.fn(),
    });

    expect(screen.queryByRole("group", { name: "Add collections" })).not.toBeInTheDocument();
  });

  it("lists collections in no group without a heading", () => {
    renderWithQueryClient(CollectionGroupMembers, {
      members: [],
      set: false,
      candidates: [collection({ id: 5, title: "Loose", collection_group: null })],
      busy: false,
      onadd: vi.fn(async () => []),
    });
    expect(screen.getByRole("checkbox", { name: "Loose" })).toBeInTheDocument();
  });
});
