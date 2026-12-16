import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import CatalogDraftsCard from "../../../../lib/components/catalog/CatalogDraftsCard.svelte";
import { catalogRow } from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { renderWithQueryClient } from "../../../helpers/render";

const { discardDrafts } = vi.hoisted(() => ({ discardDrafts: vi.fn(async () => 1) }));
vi.mock("../../../../lib/features/catalog/catalogDrafts", () => ({ discardDrafts }));

describe("CatalogDraftsCard", () => {
  it("discards only the drafts the dialog counted", async () => {
    const first = catalogRow({ entry_key: "tmdb-1", has_draft: true });
    const { rerender } = renderWithQueryClient(CatalogDraftsCard, { entries: [first] });

    await fireEvent.click(screen.getByRole("button", { name: "Discard drafts (1)" }));
    // A draft saved elsewhere while the dialog is open.
    await rerender({ entries: [first, catalogRow({ entry_key: "tmdb-2", has_draft: true })] });
    await answerConfirmation(true);

    await waitFor(() => expect(discardDrafts).toHaveBeenCalledWith([first]));
    expect(await screen.findByText("Discarded 1 draft.")).toBeInTheDocument();
  });
});
