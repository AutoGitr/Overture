import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import { getSettingsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import SettingsPopup from "../../../lib/popups/SettingsPopup.svelte";
import { storeCatalogStatus } from "../../../lib/realtime/cache";
import { queryClient } from "../../../lib/rest/queryClient";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../lib/stores/uiState.svelte";
import { mockFetchRoutes } from "../../helpers/fetch";
import { appSettings, catalogStatus } from "../../helpers/fixtures";
import { renderWithQueryClient } from "../../helpers/render";

describe("OvertureDB in Settings", () => {
  beforeEach(() => {
    queryClient.clear();
    uiState.openPopupByName("settings");
    const settings = appSettings();
    settingsState.load(settings);
    queryClient.setQueryData(getSettingsOptions().queryKey, settings);
  });

  it("saves the switch apart from the app settings", async () => {
    storeCatalogStatus(catalogStatus({ enabled: false }));
    const { calls } = mockFetchRoutes({
      "/api/settings": appSettings(),
      "/api/catalog/enabled": catalogStatus({ enabled: true }),
    });
    renderWithQueryClient(SettingsPopup);
    expect(
      screen.getByRole("checkbox", { name: "Browse OvertureDB in the sidebar" }),
    ).toBeDisabled();

    await fireEvent.click(await screen.findByRole("checkbox", { name: "Enable OvertureDB" }));
    expect(
      screen.getByRole("checkbox", { name: "Browse OvertureDB in the sidebar" }),
    ).toBeEnabled();
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(uiState.openPopup).toBeNull());
    const enabled = calls.find((call) => call.url === "/api/catalog/enabled");
    expect(JSON.parse(String(enabled?.init.body))).toEqual({ enabled: true });
  });

  it("keeps the switch as turned when the catalog status refreshes before Save", async () => {
    storeCatalogStatus(catalogStatus({ enabled: false }));
    const { calls } = mockFetchRoutes({
      "/api/settings": appSettings(),
      "/api/catalog/enabled": catalogStatus({ enabled: true }),
    });
    renderWithQueryClient(SettingsPopup);

    await fireEvent.click(await screen.findByRole("checkbox", { name: "Enable OvertureDB" }));
    // A catalog event lands while the popup is open.
    storeCatalogStatus(catalogStatus({ enabled: false, repo_url: "https://example.invalid/new" }));
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(uiState.openPopup).toBeNull());
    const enabled = calls.find((call) => call.url === "/api/catalog/enabled");
    expect(JSON.parse(String(enabled?.init.body))).toEqual({ enabled: true });
  });

  it("saves the No theme flag with the app settings and leaves the switch alone", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    const { calls } = mockFetchRoutes({ "/api/settings": appSettings() });
    renderWithQueryClient(SettingsPopup);

    await fireEvent.click(
      await screen.findByRole("checkbox", { name: "Trust OvertureDB's No theme flag" }),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(uiState.openPopup).toBeNull());
    expect(calls.some((call) => call.url === "/api/catalog/enabled")).toBe(false);
    const saved = calls.find((call) => call.url === "/api/settings");
    expect(JSON.parse(String(saved?.init.body))).toMatchObject({ overturedb_no_theme: false });
  });

  it("keeps the saved settings and says why when the switch cannot be turned", async () => {
    storeCatalogStatus(catalogStatus({ enabled: false }));
    mockFetchRoutes({
      "/api/settings": appSettings(),
      "/api/catalog/enabled": () => Response.json({ detail: "A sync is running" }, { status: 409 }),
    });
    renderWithQueryClient(SettingsPopup);

    await fireEvent.click(await screen.findByRole("checkbox", { name: "Enable OvertureDB" }));
    await fireEvent.click(screen.getByLabelText("Increase contrast"));
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText(
        "Settings saved, but OvertureDB could not be turned on: A sync is running",
      ),
    ).toBeInTheDocument();
    expect(uiState.openPopup).toBe("settings");
    expect(document.documentElement).toHaveAttribute("data-contrast", "more");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("saves whether the catalog is browsed in the sidebar", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    const { calls } = mockFetchRoutes({ "/api/settings": appSettings() });
    renderWithQueryClient(SettingsPopup);
    const browse = await screen.findByRole<HTMLInputElement>("checkbox", {
      name: "Browse OvertureDB in the sidebar",
    });
    const browsed = browse.checked;

    await fireEvent.click(browse);
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(uiState.openPopup).toBeNull());
    const saved = calls.find((call) => call.init.method !== "GET");
    expect(JSON.parse(String(saved?.init.body))).toMatchObject({ overturedb_browse: !browsed });
  });
});
