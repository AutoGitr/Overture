import { screen, waitFor } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { beforeEach, describe, expect, it } from "vitest";
import { getCatalogStatusOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import CatalogLayout from "../../../../lib/router/pages/CatalogLayout.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockOutage } from "../../../helpers/fetch";
import { appSettings, catalogStatus } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

const children = createRawSnippet(() => ({ render: () => "<p>Catalog page</p>" }));

describe("catalog layout", () => {
  beforeEach(async () => {
    queryClient.clear();
    await navigate("/overturedb/shows/:entrySlug", { params: { entrySlug: "tmdb-1399" } });
  });

  it("shows the catalog while it can be browsed", () => {
    settingsState.load(appSettings());
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    renderWithQueryClient(CatalogLayout, { children });
    expect(screen.getByText("Catalog page")).toBeInTheDocument();
    expect(route.pathname).toBe("/overturedb/shows/tmdb-1399");
  });

  it("says why the catalog cannot be shown while its status fails to load", async () => {
    settingsState.load(appSettings());
    mockOutage({ "/api/catalog/status": catalogStatus() });
    renderWithQueryClient(CatalogLayout, { children });
    expect(await screen.findByRole("button", { name: "Retry OvertureDB" })).toBeInTheDocument();
    expect(route.pathname).toBe("/overturedb/shows/tmdb-1399");
  });

  it.each([
    ["OvertureDB is off", { enabled: false }, true],
    ["sidebar browsing is off", {}, false],
  ] as const)("returns to the library tab while %s", async (_case, status, browse) => {
    settingsState.load(appSettings({ overturedb_browse: browse }));
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus(status));
    renderWithQueryClient(CatalogLayout, { children });
    expect(screen.queryByText("Catalog page")).toBeNull();
    await waitFor(() => expect(route.pathname).toBe("/shows"));
  });
});
