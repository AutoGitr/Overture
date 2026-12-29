import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type { AppSettingsRead } from "../../../../generated/rest/types.gen";
import GlobalCollectionDefaults from "../../../../lib/components/settings/GlobalCollectionDefaults.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings, collectionCapabilities } from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient, retryEach } from "../../../helpers/render";

function renderDefaults(configured: Partial<AppSettingsRead>) {
  settingsState.load(appSettings(configured));
  const draft = $state(settingsState.toUpdatePayload());
  renderWithQueryClient(GlobalCollectionDefaults, { draft: { current: draft } });
  return draft;
}

describe("GlobalCollectionDefaults", () => {
  beforeEach(() => queryClient.clear());

  it("keeps each service's request defaults, reading its profiles again after a failure", async () => {
    let down = true;
    mockFetchRoutes({
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/arr-options": () =>
        down
          ? Response.json({ detail: "Sonarr is away" }, { status: 400 })
          : Response.json({ quality_profiles: [{ id: 4, label: "HD" }] }),
    });
    const draft = renderDefaults({ radarr_configured: true, sonarr_configured: true });
    const [, searchSonarr] = await screen.findAllByLabelText("Search when added");
    const search = draft.sonarr_search;
    await screen.findByRole("button", { name: "Retry Sonarr options" });
    down = false;
    await retryEach("Sonarr options", "Radarr options");

    await chooseOption(screen.getByLabelText("Sonarr quality profile"), "HD");
    await fireEvent.click(searchSonarr!);

    expect(draft.sonarr_quality_profile_id).toBe(4);
    expect(draft.sonarr_search).toBe(!search);

    await chooseOption(screen.getByLabelText("Sonarr quality profile"), "None");
    expect(draft.sonarr_quality_profile_id).toBeNull();
  });

  it("offers Sonarr's alone without Radarr", async () => {
    mockFetchRoutes({
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/arr-options": { quality_profiles: [] },
    });
    renderDefaults({ sonarr_configured: true });
    expect(await screen.findByLabelText("Sonarr quality profile")).toBeInTheDocument();
    expect(screen.queryByLabelText("Radarr quality profile")).toBeNull();
  });

  it("leaves a default as it was when its number is cleared", async () => {
    mockFetchRoutes({ "/api/collections/capabilities": collectionCapabilities() });
    const draft = renderDefaults({});
    const minimum = draft.collection_minimum_items;
    await fireEvent.input(screen.getByLabelText("Minimum members"), { target: { value: "" } });
    expect(draft.collection_minimum_items).toBe(minimum);

    const imports = draft.collection_import_unmanaged;
    await fireEvent.click(screen.getByLabelText("Import new server collections as unmanaged"));
    expect(draft.collection_import_unmanaged).toBe(!imports);
  });

  it("edits the global defaults under their own names and where requests go", async () => {
    mockFetchRoutes({
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/arr-options": { quality_profiles: [{ id: 4, label: "HD" }] },
    });
    const draft = renderDefaults({ radarr_configured: true, tmdb_configured: true });
    await chooseOption(screen.getByLabelText("Sync mode"), "Append");
    expect(draft.collection_sync_mode).toBe("append");
    await fireEvent.input(screen.getByLabelText("Sort title"), { target: { value: "" } });
    expect(draft.collection_sort_title_format).toBe("");
    await chooseOption(screen.getByLabelText("Collection mode"), "Hide collection");
    expect(draft.collection_mode_default).toBe("hide");
    await fireEvent.input(screen.getByLabelText("TMDB region"), { target: { value: "SE" } });
    expect(draft.tmdb_region).toBe("SE");
    await chooseOption(screen.getByLabelText("Radarr quality profile"), "HD");
    expect(draft.radarr_quality_profile_id).toBe(4);
    expect(screen.queryByLabelText("Sonarr quality profile")).toBeNull();
    await fireEvent.click(screen.getByLabelText("Sync mode"));
    expect(screen.queryByRole("option", { name: /^Default/ })).toBeNull();
  });
});
