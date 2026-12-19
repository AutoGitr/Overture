import { appSettings, catalogStatus, mediaServers } from "../../helpers/fixtures";
import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getSettingsOptions,
  listCollectionsOptions,
  listItemsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { DEFAULT_APP_SETTINGS } from "../../../generated/settings";
import SettingsPopup from "../../../lib/popups/SettingsPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError } from "../../../lib/rest/transport";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../lib/stores/uiState.svelte";
import { chooseOption, renderWithQueryClient } from "../../helpers/render";

const updateSettings = vi.hoisted(() => vi.fn());
const getSettings = vi.hoisted(() => vi.fn());
const getCatalogStatus = vi.hoisted(() => vi.fn());
const setCatalogEnabled = vi.hoisted(() => vi.fn());
vi.mock("../../../generated/rest/sdk.gen", () => ({
  updateSettings,
  getSettings,
  getCatalogStatus,
  setCatalogEnabled,
}));

function storedSettings() {
  return {
    ...settingsState.toUpdatePayload(),
    media_servers: mediaServers("plex"),
    collection_themes_unavailable: null,
    collections_supported: true,
    tmdb_configured: false,
    mdblist_configured: false,
    radarr_configured: false,
    sonarr_configured: false,
    art_download_workers: 1,
    theme_download_workers: 1,
    updated_at: null,
  };
}

describe("SettingsPopup", () => {
  beforeEach(() => {
    queryClient.clear();
    getCatalogStatus.mockResolvedValue(catalogStatus());
    uiState.openPopupByName("settings");
    settingsState.load(
      appSettings({
        workflow: "art",
        auto_match_art: true,
        min_duration_seconds: 30,
        max_duration_seconds: 300,
        aspect_ratio_tolerance: "strict",
        auto_advance: "off",
        auto_unmonitor: "off",
      }),
    );
    queryClient.setQueryData(getSettingsOptions().queryKey, storedSettings());
    getSettings.mockResolvedValue(storedSettings());
  });

  it("closes without saving when cancel is clicked", async () => {
    updateSettings.mockResolvedValue(storedSettings());
    renderWithQueryClient(SettingsPopup);

    await chooseOption(screen.getByRole("combobox", { name: "Workflow" }), "Themes");
    await fireEvent.click(screen.getByText("Cancel"));

    expect(settingsState.current.workflow).toBe("art");
    expect(uiState.openPopup).toBeNull();
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it("collapses a section and keeps it closed when the settings open again", async () => {
    const { unmount } = renderWithQueryClient(SettingsPopup);
    const collections = screen.getByRole("button", { name: /^Collections/ });
    expect(collections).toHaveAttribute("aria-expanded", "true");

    await fireEvent.click(collections);
    unmount();
    renderWithQueryClient(SettingsPopup);

    expect(screen.getByRole("button", { name: /^Collections/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("names the media server as users know it", async () => {
    renderWithQueryClient(SettingsPopup);

    expect(await screen.findByLabelText("Skip TMDB images from Plex")).toBeInTheDocument();
    expect(screen.getByLabelText("Disable fetching art from Plex")).toBeInTheDocument();
  });

  it("does not expose the removed resolution pre-filter setting", () => {
    renderWithQueryClient(SettingsPopup);

    expect(screen.queryByText("Disable resolution pre-filtering")).not.toBeInTheDocument();
  });

  it("saves the workflow and completion policy independently of navigation", async () => {
    updateSettings.mockResolvedValue({
      ...storedSettings(),
      workflow: "art_and_themes",
      auto_unmonitor: "art_and_theme",
      auto_advance: "off",
    });
    renderWithQueryClient(SettingsPopup);
    await chooseOption(screen.getByRole("combobox", { name: "Workflow" }), "Art & Themes");
    await chooseOption(screen.getByLabelText("Auto-unmonitor"), "Art and theme complete");
    expect(screen.getByLabelText("Skip completed slots and items")).toBeDisabled();
    expect(screen.queryByLabelText("Default Tab")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Auto-advance delay")).not.toBeInTheDocument();
    await fireEvent.click(screen.getByText("Save"));
    await waitFor(() => {
      expect(updateSettings).toHaveBeenCalledWith({
        body: expect.objectContaining({
          workflow: "art_and_themes",
          auto_unmonitor: "art_and_theme",
          auto_advance: "off",
        }),
        throwOnError: true,
      });
      expect(settingsState.current.auto_unmonitor).toBe("art_and_theme");
    });
  });

  it("chooses an auto-advance mode, enabling Skip completed once it moves on", async () => {
    updateSettings.mockResolvedValue({ ...storedSettings(), auto_advance: "slots" });
    renderWithQueryClient(SettingsPopup);
    expect(screen.getByLabelText("Skip completed slots and items")).toBeDisabled();
    await fireEvent.click(screen.getByRole("radio", { name: "Slots" }));
    expect(screen.getByLabelText("Skip completed slots and items")).toBeEnabled();
    await fireEvent.click(screen.getByText("Save"));
    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        body: expect.objectContaining({ auto_advance: "slots" }),
        throwOnError: true,
      }),
    );
  });

  it("saves editable settings and applies the returned server settings", async () => {
    updateSettings.mockResolvedValue({
      ...storedSettings(),
      workflow: "themes",
      auto_match_art: false,
    });
    renderWithQueryClient(SettingsPopup);

    const defaultTabSelect = screen.getByRole("combobox", { name: "Workflow" });
    await chooseOption(defaultTabSelect, "Themes");
    await fireEvent.click(screen.getByText("Save"));

    await waitFor(() => {
      expect(updateSettings).toHaveBeenCalledWith({
        body: expect.objectContaining({
          workflow: "themes",
        }),
        throwOnError: true,
      });
      expect(settingsState.current.workflow).toBe("themes");
      expect(uiState.openPopup).toBeNull();
    });
  });

  it("saves theme loudness normalization, on by default", async () => {
    updateSettings.mockResolvedValue({ ...storedSettings(), normalize_theme_loudness: false });
    renderWithQueryClient(SettingsPopup);

    const normalize = screen.getByLabelText("Normalize theme loudness");
    expect(normalize).toBeChecked();
    await fireEvent.click(normalize);
    await fireEvent.click(screen.getByText("Save"));

    await waitFor(() => {
      expect(updateSettings).toHaveBeenCalledWith({
        body: expect.objectContaining({ normalize_theme_loudness: false }),
        throwOnError: true,
      });
      expect(settingsState.current.normalize_theme_loudness).toBe(false);
    });
  });

  it.each([
    ["lenient", true],
    ["strict", false],
  ] as const)(
    "refreshes library items only when the aspect ratio tolerance changes (%s)",
    async (tolerance, refreshed) => {
      const itemsKey = listItemsOptions({ query: { media_type: "movie" } }).queryKey;
      const collectionsKey = listCollectionsOptions().queryKey;
      queryClient.setQueryData(collectionsKey, []);
      queryClient.setQueryData(itemsKey, { items: [], total: 0 });
      updateSettings.mockResolvedValue({ ...storedSettings(), aspect_ratio_tolerance: tolerance });
      renderWithQueryClient(SettingsPopup);

      await chooseOption(
        screen.getByLabelText("Aspect ratio control"),
        tolerance === "lenient" ? /^Lenient/ : /^Strict/,
      );
      await fireEvent.click(screen.getByText("Save"));

      await waitFor(() => expect(uiState.openPopup).toBeNull());
      expect(queryClient.getQueryState(itemsKey)?.isInvalidated).toBe(refreshed);
      expect(queryClient.getQueryState(collectionsKey)?.isInvalidated).toBe(true);
    },
  );

  it("shows why saving failed", async () => {
    updateSettings.mockRejectedValue(new Error("Settings are read-only"));
    renderWithQueryClient(SettingsPopup);

    await fireEvent.click(screen.getByText("Save"));

    expect(await screen.findByText("Settings are read-only")).toBeInTheDocument();
  });

  it("persists and applies appearance only when settings are saved", async () => {
    updateSettings.mockResolvedValue({ ...storedSettings(), workflow: "art" });
    renderWithQueryClient(SettingsPopup);
    const theme = within(screen.getByRole("radiogroup", { name: "Theme" }));
    expect(theme.getByLabelText("System")).toBeChecked();
    await fireEvent.click(theme.getByLabelText("Light"));
    await fireEvent.click(screen.getByLabelText("Increase contrast"));
    expect(localStorage.getItem("theme")).toBeNull();

    await fireEvent.click(screen.getByText("Save"));

    await waitFor(() => {
      expect(localStorage.getItem("theme")).toBe(JSON.stringify("light"));
      expect(document.documentElement).toHaveAttribute("data-theme", "light");
      expect(document.documentElement).toHaveAttribute("data-contrast", "more");
    });
  });

  it("persists and applies a custom accent when edited and saved", async () => {
    updateSettings.mockResolvedValue({ ...storedSettings(), workflow: "art" });
    renderWithQueryClient(SettingsPopup);

    const accentInput = screen.getByLabelText("Accent color hex value");
    await fireEvent.focus(accentInput);
    await fireEvent.input(accentInput, { target: { value: "ff0055" } });
    await fireEvent.blur(accentInput);

    await fireEvent.click(screen.getByText("Save"));

    await waitFor(() => {
      expect(localStorage.getItem("accentColor")).toBe(JSON.stringify("#ff0055"));
      expect(document.documentElement.style.getPropertyValue("--accent-color")).toBe("#ff0055");
    });
  });

  it("prevents saving defaults when settings are unavailable and initializes after retry", async () => {
    queryClient.clear();
    getSettings.mockRejectedValue(new ApiError("Settings unavailable", 503));
    renderWithQueryClient(SettingsPopup);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(await screen.findByRole("alert", {}, { timeout: 5000 })).toHaveTextContent(
      "Settings unavailable",
    );
    expect(screen.getByRole("combobox", { name: "Workflow" })).toBeDisabled();
    getSettings.mockResolvedValue(appSettings({ workflow: "themes" }));
    await fireEvent.click(screen.getByRole("button", { name: "Retry settings" }));
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Workflow" })).toHaveTextContent("Themes"),
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it("keeps an in-progress settings draft when a background refresh arrives", async () => {
    renderWithQueryClient(SettingsPopup);
    await chooseOption(screen.getByRole("combobox", { name: "Workflow" }), "Themes");
    queryClient.setQueryData(getSettingsOptions().queryKey, {
      ...storedSettings(),
      min_duration_seconds: 45,
    });
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Workflow" })).toHaveTextContent("Themes"),
    );
    expect(screen.getByLabelText("Shortest theme (seconds)")).toHaveValue(30);
  });

  it("puts every field back to its default, and saves them only on Save", async () => {
    updateSettings.mockResolvedValue(storedSettings());
    renderWithQueryClient(SettingsPopup);
    await fireEvent.click(screen.getByLabelText("Increase contrast"));

    await fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));

    expect(screen.getByLabelText("Increase contrast")).not.toBeChecked();
    expect(updateSettings).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(updateSettings).toHaveBeenCalledOnce());
    expect(updateSettings.mock.calls[0]?.[0].body).toMatchObject({
      min_duration_seconds: DEFAULT_APP_SETTINGS.min_duration_seconds,
      aspect_ratio_tolerance: DEFAULT_APP_SETTINGS.aspect_ratio_tolerance,
      workflow: DEFAULT_APP_SETTINGS.workflow,
    });
  });

  it("saves every field of the form, once", async () => {
    settingsState.load({ ...settingsState.current, tmdb_configured: true, auto_advance: "slots" });
    const saving = Promise.withResolvers<ReturnType<typeof storedSettings>>();
    updateSettings.mockReset().mockReturnValue(saving.promise);
    renderWithQueryClient(SettingsPopup);
    const before = settingsState.toUpdatePayload();
    const toggles = {
      "Auto-match art on load": "auto_match_art",
      "Auto-search themes on load": "auto_search_themes",
      "Skip completed slots and items": "auto_advance_skip_completed",
      "Skip TMDB images from Plex": "skip_media_server_tmdb_urls",
      "Disable fetching art from Plex": "disable_media_server_art",
      "Show art from Mediux": "mediux_art",
    } as const;
    for (const label of Object.keys(toggles)) await fireEvent.click(screen.getByLabelText(label));
    await chooseOption(screen.getByLabelText("TMDB and Mediux image languages"), "All languages");
    await fireEvent.input(screen.getByLabelText("Theme search query"), {
      target: { value: "{title} ost" },
    });
    await fireEvent.input(screen.getByLabelText("Shortest theme (seconds)"), {
      target: { value: "15" },
    });
    await fireEvent.input(screen.getByLabelText("Longest theme (seconds)"), {
      target: { value: "90" },
    });
    const contrast = screen.getByLabelText("Increase contrast");
    await fireEvent.click(contrast);
    await fireEvent.click(contrast);
    await fireEvent.click(screen.getByLabelText("Show background image"));

    const save = screen.getByRole("button", { name: "Save" });
    void fireEvent.click(save);
    void fireEvent.click(save);
    expect(await screen.findByRole("button", { name: "Saving..." })).toBeDisabled();
    expect(updateSettings).toHaveBeenCalledOnce();
    expect(updateSettings.mock.calls[0]?.[0].body).toMatchObject({
      ...Object.fromEntries(Object.values(toggles).map((field) => [field, !before[field]])),
      art_language_filter: "all",
      theme_search_format: "{title} ost",
      min_duration_seconds: 15,
      max_duration_seconds: 90,
    });
    saving.resolve(storedSettings());
    await waitFor(() => expect(uiState.openPopup).toBeNull());
  });

  it("saves without OvertureDB's switch while its status is unknown", async () => {
    getCatalogStatus.mockRejectedValue(new ApiError("Catalog away", 400));
    updateSettings.mockReset().mockResolvedValue(storedSettings());
    renderWithQueryClient(SettingsPopup);
    const retry = await screen.findByRole("button", { name: "Retry OvertureDB status" });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(uiState.openPopup).toBeNull());
    expect(setCatalogEnabled).not.toHaveBeenCalled();

    getCatalogStatus.mockResolvedValue(catalogStatus({ enabled: true }));
    await fireEvent.click(retry);
    const enabled = await screen.findByLabelText("Enable OvertureDB");
    setCatalogEnabled.mockRejectedValue(new Error("Sync is running"));
    await fireEvent.click(enabled);
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText(
        "Settings saved, but OvertureDB could not be turned off: Sync is running",
      ),
    ).toBeInTheDocument();
    getCatalogStatus.mockResolvedValue(catalogStatus({ enabled: false }));
    await queryClient.refetchQueries();
    await fireEvent.click(enabled);
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText(
        "Settings saved, but OvertureDB could not be turned on: Sync is running",
      ),
    ).toBeInTheDocument();
    setCatalogEnabled.mockResolvedValue(catalogStatus({ enabled: true }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(uiState.openPopup).toBeNull());

    uiState.openPopupByName("settings");
    await fireEvent.click(screen.getByRole("button", { name: "Close popup" }));
    expect(uiState.openPopup).toBeNull();
  });
});
