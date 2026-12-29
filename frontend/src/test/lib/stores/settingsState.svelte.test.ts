import { appSettings, mediaServers } from "../../helpers/fixtures";
import { dehydrate, hydrate, QueryClient } from "@tanstack/svelte-query";
import { afterEach, describe, expect, it } from "vitest";
import { getSettingsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import { DEFAULT_APP_SETTINGS } from "../../../generated/settings";
import { queryClient } from "../../../lib/rest/queryClient";
import { settingsState } from "../../../lib/stores/settingsState.svelte";

describe("settingsState", () => {
  afterEach(() => {
    queryClient.clear();
    settingsState.reset();
  });

  it("takes settings restored from a saved cache", () => {
    const saved = new QueryClient();
    saved.setQueryData(getSettingsOptions().queryKey, appSettings({ workflow: "themes" }));

    hydrate(queryClient, dehydrate(saved));

    expect(settingsState.current.workflow).toBe("themes");
  });

  it("starts from the backend's generated defaults", () => {
    expect(settingsState.toUpdatePayload()).toEqual(DEFAULT_APP_SETTINGS);
    expect(settingsState.current.auto_match_art).toBe(false);
    expect(settingsState.current.auto_advance_skip_completed).toBe(true);
  });

  it("replaces the complete settings response on load", () => {
    settingsState.load(appSettings({ workflow: "themes", auto_match_art: true }));
    settingsState.load(
      appSettings({ workflow: "art_and_themes", media_servers: mediaServers("jellyfin") }),
    );

    expect(settingsState.current.workflow).toBe("art_and_themes");
    expect(settingsState.current.auto_match_art).toBe(DEFAULT_APP_SETTINGS.auto_match_art);
    expect(settingsState.media_server_name).toBe("Jellyfin");
    expect(settingsState.initial_slot).toBe("poster");
  });

  it("leaves read-only environment fields out of the update payload", () => {
    settingsState.load(
      appSettings({
        workflow: "themes",
        media_servers: mediaServers("plex"),
        tmdb_configured: true,
        art_download_workers: 4,
        skip_media_server_tmdb_urls: true,
      }),
    );

    const payload = settingsState.toUpdatePayload();

    expect(payload).toMatchObject({ workflow: "themes", skip_media_server_tmdb_urls: true });
    expect(settingsState.servers.map((server) => server.type)).toEqual(["plex"]);
    expect(payload).not.toHaveProperty("media_servers");
    expect(payload).not.toHaveProperty("tmdb_configured");
    expect(payload).not.toHaveProperty("art_download_workers");
    expect(payload).not.toHaveProperty("theme_download_workers");
  });

  it("names the chosen servers in a sentence", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin", "emby") }));
    expect(settingsState.serverNames([1, 2, 3])).toBe("Plex, Jellyfin, and Emby");
    expect(settingsState.serverNames([2])).toBe("Jellyfin");
    expect(settingsState.serverNames([])).toBe("media server");
  });
});
