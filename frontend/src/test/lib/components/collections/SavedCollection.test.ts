import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import { queryClient } from "../../../../lib/rest/queryClient";
import { goToCollection } from "../../../../lib/router/routes";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import {
  appSettings,
  collectionCapabilities,
  collectionDetail,
  collectionRule,
  mediaSummary as mediaItem,
} from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

const members = [mediaItem({ id: 1, title: "First", library_id: "movies", server_item_id: "m1" })];
const detail = collectionDetail({
  id: 12,
  title: "Saga",
  library_ids: ["movies"],
  member_ids: members.map((member) => member.id),
  child_count: 1,
});
const rule = collectionRule();

/** The Plex library the collection's rule names, which lets it be smart. */
const plexMovies = rule.libraries.map((library) => ({
  id: library.library_id,
  title: "Movies",
  media_type: "movie" as const,
  server_id: 1,
  count: 1,
}));

describe("a saved collection's form", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings());
  });

  it("switches criteria to a Plex smart collection with Plex's fields and sorts", async () => {
    let saved: unknown = null;
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": plexMovies,
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/12": ({ init }: { init: RequestInit }) => {
        if (init.method !== "PUT") return Response.json({ ...detail, rule });
        saved = JSON.parse(String(init.body)).rule;
        return Response.json({ ...detail, rule });
      },
    });
    goToCollection(detail);
    renderWithQueryClient(CollectionPage);

    const content = within(await screen.findByRole("region", { name: "Collection content" }));
    const settings = within(screen.getByRole("region", { name: "Collection settings" }));
    await fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    const field = await content.findByLabelText("Criteria condition 1 field");
    await fireEvent.click(field);
    expect(screen.queryByRole("option", { name: "HDR" })).toBeNull();
    await fireEvent.keyDown(field, { key: "Escape" });

    const sort = settings.getByLabelText("Sort");
    await fireEvent.click(sort);
    expect(screen.getByRole("option", { name: /^Custom/ })).toBeInTheDocument();
    await fireEvent.keyDown(sort, { key: "Escape" });

    await fireEvent.click(content.getByLabelText("Smart"));
    await fireEvent.click(field);
    expect(screen.getByRole("option", { name: "HDR" })).toBeInTheDocument();
    await fireEvent.keyDown(field, { key: "Escape" });

    await fireEvent.click(sort);
    expect(screen.queryByRole("option", { name: /^Custom/ })).toBeNull();
    await fireEvent.click(screen.getByRole("option", { name: "Critic rating (highest first)" }));
    await fireEvent.input(settings.getByLabelText(/^Limit/), { target: { value: "25" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saved).not.toBeNull());
    expect(saved).toMatchObject({
      smart: true,
      limit: 25,
      order_type: "critic_rating.desc",
      libraries: rule.libraries,
    });
  });

  it("shows a set's collection as the kind its set decides, without offering to switch", async () => {
    const generated = { ...detail, generated_value: "Action", collection_group: "Genres" };
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/12": { ...generated, rule },
    });
    goToCollection(generated);
    renderWithQueryClient(CollectionPage);

    const content = within(await screen.findByRole("region", { name: "Collection content" }));
    expect(await content.findByLabelText("Smart")).toBeDisabled();
    expect(content.getByLabelText("Regular")).toBeDisabled();
    expect(
      content.getByText(/Its group's set decides whether its collections are smart/),
    ).toBeInTheDocument();
    expect(content.queryByRole("button", { name: /^Switch to/ })).toBeNull();
  });

  it("saves a set's collection's own settings with the set's criteria as they are", async () => {
    const generated = { ...detail, generated_value: "Action", collection_group: "Genres", rule };
    let putBody: unknown = null;
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/12": ({ init }: { init: RequestInit }) => {
        if (init.method === "PUT") putBody = JSON.parse(String(init.body));
        return Response.json(generated);
      },
    });
    goToCollection(generated);
    renderWithQueryClient(CollectionPage);

    const display = within(await screen.findByRole("region", { name: "Collection settings" }));
    await fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    await fireEvent.input(display.getByLabelText(/^Sort title$/i), {
      target: { value: "~{title}" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(putBody).toMatchObject({
        title: generated.title,
        rule: { libraries: rule.libraries, smart: rule.smart, sort_title_format: "~{title}" },
      }),
    );
  });

  it("saves display, seasonal and Plex visibility choices", async () => {
    let putBody: unknown = null;
    // Per-user filtering is a smart collection's.
    const smartRule = { ...rule, smart: true };
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/library/libraries": [
        { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 1 },
      ],
      "/api/library/items": { items: members },
      "/api/collections/12": ({ init }: { init: RequestInit }) => {
        if (init.method === "PUT") {
          putBody = JSON.parse(String(init.body));
          return Response.json({ ...detail, ...JSON.parse(String(init.body)) });
        }
        return Response.json({ ...detail, kind: "smart", rule: smartRule });
      },
    });
    goToCollection(detail);
    renderWithQueryClient(CollectionPage);

    const display = within(await screen.findByRole("region", { name: "Collection settings" }));
    await fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    await fireEvent.input(display.getByLabelText(/^Summary$/i), {
      target: { value: "{title} - {group}" },
    });
    const schedule = within(screen.getByRole("region", { name: "Collection schedule" }));
    await fireEvent.click(screen.getByRole("button", { name: "Active dates" }));
    // A collection's blank dates are its group's, not all year.
    expect(schedule.getByText(/^Blank takes the group's dates/)).toBeInTheDocument();
    await fireEvent.input(schedule.getByLabelText(/^Active from/i), {
      target: { value: "12-15" },
    });
    await fireEvent.input(schedule.getByLabelText(/^Active until/i), {
      target: { value: "01-05" },
    });
    await chooseOption(await display.findByLabelText(/Shared users' home/i), "Show");
    await chooseOption(display.getByLabelText(/Collection filtering/i), "Admin's library");
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(putBody).not.toBeNull());
    const {
      last_error: _error,
      last_synced_at: _synced,
      source_summary: _summary,
      ...saved
    } = smartRule;
    // Each choice is sent once, in the rule.
    expect(putBody).toEqual({
      title: detail.title,
      collection_group: detail.collection_group,
      tmdb_collection_id: detail.tmdb_collection_id,
      rule: {
        ...saved,
        summary_format: "{title} - {group}",
        active_start_mmdd: "12-15",
        active_end_mmdd: "01-05",
        visible_shared: true,
        collection_filtering: "admin",
      },
    });
  });
});
