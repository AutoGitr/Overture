import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getCatalogCountsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../lib/rest/queryClient";
import OvertureDbPopup from "../../../lib/popups/OvertureDbPopup.svelte";
import { storeCatalogStatus } from "../../../lib/realtime/cache";
import { serverClock } from "../../../lib/stores/serverClock";
import { catalogSyncState } from "../../../lib/stores/jobStates.svelte";
import { uiState } from "../../../lib/stores/uiState.svelte";
import { mockFetchRoutes, mockOutage } from "../../helpers/fetch";
import { catalogRow, catalogStatus } from "../../helpers/fixtures";
import { answerConfirmation } from "../../helpers/notifications";
import { renderWithQueryClient, retryEach } from "../../helpers/render";

const failure = (detail: string) => () => Response.json({ detail }, { status: 404 });

describe("OvertureDbPopup", () => {
  beforeEach(() => {
    catalogSyncState.reset();
    uiState.closePopup();
    queryClient.clear();
    queryClient.setQueryData(getCatalogCountsOptions().queryKey, {
      movies: 0,
      shows: 0,
      collections: 0,
      drafts: 0,
    });
  });

  it("renders the repository as a clickable link when configured", () => {
    storeCatalogStatus(catalogStatus());

    renderWithQueryClient(OvertureDbPopup);

    const link = screen.getByRole("link", { name: "https://github.com/AutoGitr/OvertureDB" });
    expect(link).toHaveAttribute("href", "https://github.com/AutoGitr/OvertureDB");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("renders Not configured when repo_url is absent", () => {
    storeCatalogStatus(catalogStatus({ enabled: false, repo_url: "" }));

    renderWithQueryClient(OvertureDbPopup);

    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByText("Not configured")).toBeInTheDocument();
  });

  it("shows what the last sync imported", () => {
    storeCatalogStatus(
      catalogStatus({
        last_stats: {
          entries: 130,
          collections: 0,
          items: 125,
          movies: 120,
          shows: 50,
          seasons: 75,
          errors: 0,
          catalog_url: null,
          catalog_bytes: 2048,
          catalog_uncompressed_bytes: 1024 * 1024,
          schema_version: 1,
        },
      }),
    );

    renderWithQueryClient(OvertureDbPopup);

    expect(screen.getByText("Movies").nextElementSibling).toHaveTextContent("120");
    expect(screen.getByText("Compressed").nextElementSibling).toHaveTextContent("2.0 KB");
    expect(screen.getByText("Unpacked").nextElementSibling).toHaveTextContent("1.00 MB");
    expect(screen.getByText("Schema").nextElementSibling).toHaveTextContent("1");
    expect(screen.queryByText("No synced file statistics yet.")).toBeNull();
  });

  it("counts drafts across movies, shows and collections beside export", async () => {
    storeCatalogStatus(catalogStatus());
    queryClient.setQueryData(getCatalogCountsOptions().queryKey, {
      movies: 1,
      shows: 1,
      collections: 1,
      drafts: 3,
    });
    renderWithQueryClient(OvertureDbPopup);
    expect(await screen.findByText("3 local drafts")).toBeInTheDocument();
    expect(screen.getByText("1 catalog collection")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export selections" })).toBeEnabled();
  });

  it("links a bulk contribution issue to the repository", () => {
    storeCatalogStatus(catalogStatus({ repo_url: "https://github.com/o/r/" }));

    renderWithQueryClient(OvertureDbPopup);

    expect(screen.getByRole("link", { name: "Create issue" })).toHaveAttribute(
      "href",
      "https://github.com/o/r/issues/new?template=bulk.yml",
    );
  });
});

describe("OvertureDbPopup sync", () => {
  beforeEach(() => {
    catalogSyncState.reset();
  });

  it("starts a sync and shows it running from the click", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    mockFetchRoutes({ "/api/catalog/sync": { status: "started" } });
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Sync OvertureDB Now" }));

    expect(await screen.findByRole("button", { name: "Syncing..." })).toBeDisabled();
    expect(catalogSyncState.running).toBe(true);
  });

  it("explains a sync refused because OvertureDB is disabled on the server", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    mockFetchRoutes({ "/api/catalog/sync": { status: "disabled" } });
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Sync OvertureDB Now" }));

    expect(
      await screen.findByText("Enable OvertureDB in Settings before syncing."),
    ).toBeInTheDocument();
    expect(catalogSyncState.running).toBe(false);
  });

  it("reports a failed sync request", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    mockFetchRoutes({ "/api/catalog/sync": failure("Catalog unreachable") });
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Sync OvertureDB Now" }));

    expect(await screen.findByText("Catalog unreachable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sync OvertureDB Now" })).toBeEnabled();
  });
});

describe("OvertureDbPopup export", () => {
  beforeEach(() => {
    storeCatalogStatus(catalogStatus());
    Object.defineProperties(URL, {
      createObjectURL: { configurable: true, value: vi.fn(() => "blob:selections") },
      revokeObjectURL: { configurable: true, value: vi.fn() },
    });
  });

  afterEach(() => {
    delete (URL as Partial<typeof URL>).createObjectURL;
    delete (URL as Partial<typeof URL>).revokeObjectURL;
  });

  it("downloads the saved selections as a ZIP", async () => {
    mockFetchRoutes({
      "/api/catalog/export": () =>
        new Response("zip", { headers: { "Content-Type": "application/zip" } }),
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Export selections" }));

    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    const link = click.mock.contexts[0] as HTMLAnchorElement;
    expect(link.download).toBe("overturedb-selections.zip");
    expect(link.href).toBe("blob:selections");
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:selections");
    const [[archive]] = vi.mocked(URL.createObjectURL).mock.calls as [[Blob]];
    expect(await archive.text()).toBe("zip");
  });

  it("offers to discard the drafts the export carried once it succeeds", async () => {
    serverClock.restart("2026-01-01T00:00:00.000Z");
    storeCatalogStatus(catalogStatus({ enabled: true }));
    queryClient.setQueryData(getCatalogCountsOptions().queryKey, {
      movies: 2,
      shows: 0,
      collections: 0,
      drafts: 1,
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/export": () =>
        new Response("zip", { headers: { "Content-Type": "application/zip" } }),
      "/api/catalog/catalog": ({ url }: { url: string }) =>
        Response.json(
          url.includes("media_type=movie")
            ? [
                catalogRow({ entry_key: "tmdb-1", has_draft: true }),
                catalogRow({ entry_key: "tmdb-2" }),
              ]
            : [],
        ),
      "/api/catalog/catalog/movie/drafts": { discarded: 1 },
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Export selections" }));
    await answerConfirmation(true);

    // Only drafts unchanged since the export started go.
    await waitFor(() =>
      expect(
        JSON.parse(String(calls.find((call) => call.init.method === "DELETE")?.init.body)),
      ).toEqual({
        entry_keys: ["tmdb-1"],
        exported_at: expect.stringMatching(/^2026-01-01T00:00/),
      }),
    );
    expect(await screen.findByText("Discarded 1 draft.")).toBeInTheDocument();
  });

  it("reports a failed export", async () => {
    mockFetchRoutes({ "/api/catalog/export": failure("Nothing to export") });
    renderWithQueryClient(OvertureDbPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Export selections" }));

    expect(await screen.findByText("Nothing to export")).toBeInTheDocument();
  });

  it("keeps the exported drafts when asked to, and says why they could not be discarded", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    queryClient.setQueryData(getCatalogCountsOptions().queryKey, {
      movies: 1,
      shows: 0,
      collections: 0,
      drafts: 1,
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/export": () =>
        new Response("zip", { headers: { "Content-Type": "application/zip" } }),
      "/api/catalog/catalog": failure("The catalog is locked"),
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderWithQueryClient(OvertureDbPopup);
    const exporting = screen.getByRole("button", { name: "Export selections" });

    await fireEvent.click(exporting);
    await answerConfirmation(false);
    expect(calls.some((call) => call.init.method === "DELETE")).toBe(false);
    await waitFor(() => expect(exporting).toBeEnabled());
    await fireEvent.click(exporting);
    await answerConfirmation(true);
    expect(await screen.findByText("The catalog is locked")).toBeInTheDocument();
  });
});

describe("OvertureDbPopup reads", () => {
  beforeEach(() => {
    catalogSyncState.reset();
    queryClient.clear();
  });

  it("reads its status and counts again after a failure", async () => {
    const outage = mockOutage({
      "/api/catalog/status": catalogStatus({
        enabled: true,
        catalog_url: "",
        last_synced_at: "2026-09-09T12:00:00Z",
        last_stats: { movies: 1, shows: 1, collections: 1, seasons: 1, errors: 0 } as never,
      }),
      "/api/catalog/catalog/counts": { movies: 0, shows: 0, collections: 2, drafts: 0 },
    });
    renderWithQueryClient(OvertureDbPopup);
    expect(screen.queryByText("Last sync")).toBeNull();
    await screen.findByRole("button", { name: "Retry OvertureDB status" });
    outage.restore();
    await retryEach("OvertureDB status");

    expect(await screen.findByText("Not configured")).toBeInTheDocument();
    expect(screen.getByText("Last sync").nextElementSibling).not.toHaveTextContent("Never");
    expect(screen.getByText("Schema").nextElementSibling).toHaveTextContent("Unknown");
    expect(await screen.findByText("2 catalog collections")).toBeInTheDocument();
  });

  it("reads the counts again on their own", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    const outage = mockOutage({
      "/api/catalog/catalog/counts": { movies: 0, shows: 0, collections: 0, drafts: 4 },
    });
    renderWithQueryClient(OvertureDbPopup);
    await screen.findByRole("button", { name: "Retry draft count" });
    outage.restore();
    await retryEach("draft count");
    expect(await screen.findByText("4 local drafts")).toBeInTheDocument();
  });

  it("shows why the last sync failed", () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    catalogSyncState.error = "Bad gateway";
    renderWithQueryClient(OvertureDbPopup);
    expect(screen.getByRole("alert")).toHaveTextContent("Bad gateway");
  });

  it.each(["Close popup", "Close"])("closes with %s", async (name) => {
    uiState.openPopupByName("overturedb");
    storeCatalogStatus(catalogStatus());
    renderWithQueryClient(OvertureDbPopup);
    await fireEvent.click(screen.getByRole("button", { name }));
    expect(uiState.openPopup).toBeNull();
  });
});
