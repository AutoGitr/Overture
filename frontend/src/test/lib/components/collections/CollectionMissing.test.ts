import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type { CollectionMissing as Missing } from "../../../../generated/rest/types.gen";
import CollectionMissing from "../../../../lib/components/collections/CollectionMissing.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings, collectionDetail } from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const title = {
  tmdb_id: 99,
  title: "Missing film",
  year: 2020,
  poster_url: null,
  media_type: "movie",
  requested: false,
  requestable: false,
} as const;

async function openMissing(missing: Partial<Missing>, request?: () => Response) {
  const routes = mockFetchRoutes({
    "/api/collections/12/missing": { titles: [], truncated: false, requestable: true, ...missing },
    "/api/collections/12/missing/request": request ?? (() => Response.json({})),
  });
  renderWithQueryClient(CollectionMissing, {
    collection: collectionDetail({ id: 12, media_types: ["movie", "show"] }),
  });
  return routes;
}

describe("CollectionMissing", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings({ tmdb_configured: true }));
  });

  it("says when the library lacks nothing", async () => {
    await openMissing({});
    expect(
      await screen.findByText("The library holds every title the lists do."),
    ).toBeInTheDocument();
  });

  it("lists titles no service can take, and that there are more", async () => {
    await openMissing({ titles: [title], truncated: true, requestable: false });
    expect(await screen.findByText("Missing film (2020)")).toBeInTheDocument();
    expect(screen.getByText("Only the first 100 are listed.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Request/ })).toBeNull();
  });

  it("requests every title at once, saying which failed or that none could be sent", async () => {
    let refused = false;
    const { calls } = await openMissing({ titles: [title] }, () =>
      refused
        ? Response.json({ detail: "Radarr is away" }, { status: 502 })
        : Response.json({ requested: 1, present: 2, errors: ["Alien: no root folder"] }),
    );
    const all = await screen.findByRole("button", { name: "Request all from Radarr and Sonarr" });
    await fireEvent.click(all);
    expect(
      await screen.findByText("1 requested, 2 already held. Alien: no root folder"),
    ).toBeInTheDocument();
    expect(
      JSON.parse(String(calls.find((call) => call.url.endsWith("/request"))?.init.body)),
    ).toEqual({ titles: null });

    refused = true;
    await waitFor(() => expect(all).toBeEnabled());
    await fireEvent.click(all);
    expect(await screen.findByText("Radarr is away")).toBeInTheDocument();
  });

  it("reads the lists again after a failure", async () => {
    let down = true;
    mockFetchRoutes({
      "/api/collections/12/missing": () =>
        down
          ? Response.json({ detail: "MDBList is away" }, { status: 400 })
          : Response.json({ titles: [title], truncated: false, requestable: false }),
    });
    renderWithQueryClient(CollectionMissing, { collection: collectionDetail({ id: 12 }) });
    await screen.findByRole("button", { name: "Retry missing titles" });
    down = false;
    await retryEach("missing titles");
    expect(await screen.findByText("Missing film (2020)")).toBeInTheDocument();
  });
});
