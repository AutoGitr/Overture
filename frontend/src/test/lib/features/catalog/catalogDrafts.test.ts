import { beforeEach, describe, expect, it, vi } from "vitest";
import { discardDrafts } from "../../../../lib/features/catalog/catalogDrafts";
import { catalogRow } from "../../../helpers/fixtures";

const { discardCatalogDrafts, invalidateTags } = vi.hoisted(() => ({
  discardCatalogDrafts: vi.fn(),
  invalidateTags: vi.fn(async () => {}),
}));

vi.mock("../../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../generated/rest/sdk.gen")>()),
  discardCatalogDrafts,
}));
vi.mock("../../../../lib/rest/cache", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../lib/rest/cache")>()),
  invalidateTags,
}));

describe("discardDrafts", () => {
  beforeEach(() => {
    discardCatalogDrafts.mockReset();
    invalidateTags.mockClear();
  });

  it("discards each media type's drafts and counts them", async () => {
    discardCatalogDrafts
      .mockResolvedValueOnce({ discarded: 1 })
      .mockResolvedValueOnce({ discarded: 2 });

    await expect(
      discardDrafts([
        catalogRow({ media_type: "movie", entry_key: "tmdb-1", has_draft: true }),
        catalogRow({ media_type: "show", entry_key: "tmdb-2", has_draft: true }),
        catalogRow({ media_type: "show", entry_key: "tmdb-3", has_draft: true }),
      ]),
    ).resolves.toBe(3);
    expect(discardCatalogDrafts).toHaveBeenCalledTimes(2);
  });

  it("refreshes the catalog when a later media type fails", async () => {
    discardCatalogDrafts
      .mockResolvedValueOnce({ discarded: 1 })
      .mockRejectedValueOnce(new Error("Discarding failed"));

    await expect(
      discardDrafts([
        catalogRow({ media_type: "movie", entry_key: "tmdb-1", has_draft: true }),
        catalogRow({ media_type: "show", entry_key: "tmdb-2", has_draft: true }),
      ]),
    ).rejects.toThrow("Discarding failed");

    // The movie drafts are gone on the server, so the cache must not keep them.
    expect(invalidateTags).toHaveBeenCalledWith(["catalog"]);
  });
});
