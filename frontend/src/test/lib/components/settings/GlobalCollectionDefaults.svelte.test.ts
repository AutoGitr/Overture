import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import GlobalCollectionDefaults from "../../../../lib/components/settings/GlobalCollectionDefaults.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings, collectionCapabilities, mediaServers } from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient, retryEach } from "../../../helpers/render";

function renderDefaults(arr: { radarr_configured?: boolean; sonarr_configured?: boolean }) {
  settingsState.load(
    appSettings({ media_servers: mediaServers("plex"), collections_supported: true, ...arr }),
  );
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
});
