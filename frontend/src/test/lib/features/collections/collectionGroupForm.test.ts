import { toastMessages } from "../../../helpers/notifications";
import { waitFor } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { FilterGroupOutput, LibrarySectionRead } from "../../../../generated/rest/types.gen";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { CollectionGroupForm } from "../../../../lib/features/collections/collectionGroupForm.svelte";
import type { SetGenerator } from "../../../../lib/features/collections/collectionFormShared.svelte";
import { mockFetchRoutes, heldRoute } from "../../../helpers/fetch";
import { appSettings, collectionCapabilities, mediaServers } from "../../../helpers/fixtures";
import { construct } from "../../../helpers/render";

const libraries: LibrarySectionRead[] = [
  { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 1 },
  { id: "films", title: "Films", media_type: "movie", server_id: 2, count: 1 },
  { id: "shows", title: "Shows", media_type: "show", server_id: 2, count: 1 },
];
const anything: FilterGroupOutput = { mode: "all", conditions: [], groups: [] };

function generator(overrides: Partial<SetGenerator> = {}): SetGenerator {
  return {
    aliases: [],
    criteria: anything,
    custom_values: [],
    dimension: "custom",
    exclude: [],
    include: [],
    library_ids: ["movies"],
    smart: false,
    strip_prefix: "",
    strip_suffix: "",
    title_format: "{value}",
    top: null,
    ...overrides,
  };
}

/** A form for a set over *set*, once the capabilities its libraries offer have loaded. */
async function setForm(set: SetGenerator, orderType: "custom" | "title.asc" | null = null) {
  const form = construct(
    () =>
      new CollectionGroupForm(
        () => libraries,
        () => [],
      ),
  );
  form.reset({ generator: set, order_type: orderType });
  await waitFor(() => expect(form.capabilities).toBeDefined());
  return form;
}

beforeEach(() => {
  settingsState.load(
    appSettings({ media_servers: mediaServers("plex", "jellyfin"), collections_supported: true }),
  );
  mockFetchRoutes({
    "/api/collections/defaults": {},
    "/api/collections/capabilities": collectionCapabilities(),
  });
});

afterEach(() => {
  settingsState.reset();
  queryClient.clear();
});

describe("CollectionGroupForm", () => {
  it("drops an order smart collections cannot keep when the set turns smart", async () => {
    const form = await setForm(generator(), "custom");

    form.switchKind(true);

    expect(form.generator?.smart).toBe(true);
    expect(form.current.order_type).toBeNull();
  });

  it("turns smart off once no Plex library is left, keeping an order regular ones offer", async () => {
    const form = await setForm(generator({ library_ids: ["movies", "films"], smart: true }));
    form.current.order_type = "title.asc";

    form.setLibrary("movies", false);

    expect(form.generator?.library_ids).toEqual(["films"]);
    expect(form.generator?.smart).toBe(false);
    expect(form.current.order_type).toBe("title.asc");
  });

  it("leaves a library already chosen as it is", async () => {
    const form = await setForm(generator({ smart: true }), "title.asc");

    form.setLibrary("movies", true);

    expect(form.generator?.library_ids).toEqual(["movies"]);
    expect(form.generator?.smart).toBe(true);
  });

  it("drops a custom value's criteria for media its libraries no longer hold", async () => {
    const value = { name: "Heroes", criteria: { movie: anything, show: anything } };
    const form = await setForm(
      generator({ library_ids: ["films", "shows"], custom_values: [value] }),
    );
    expect(form.mediaTypes).toEqual(["movie", "show"]);

    form.setLibrary("shows", false);

    expect(form.mediaTypes).toEqual(["movie"]);
    expect(form.generator?.custom_values[0]?.criteria).toEqual({ movie: anything });
  });

  it("counts no media for a library that is no longer configured", async () => {
    const form = await setForm(generator({ library_ids: ["gone", "shows"] }));

    expect(form.mediaTypes).toEqual(["show"]);
  });
});

describe("a group without a set", () => {
  it("has nothing to switch, split or span", async () => {
    const form = await setForm(generator());
    form.reset({ generator: null });
    form.switchKind(true);
    form.setLibrary("movies", true);
    form.chooseDimension(form.dimensions[0]!);
    form.dropUnoffered();
    expect(form.generator).toBeNull();
    expect(form.libraryIds).toEqual([]);
  });

  it("is saved once at a time, saying why it could not be", async () => {
    const form = await setForm(generator());
    const saving = heldRoute();
    mockFetchRoutes({ "/api/collection-groups/Films": saving.route });
    const saved = form.save("Films");
    await expect.poll(() => form.busy).toBe(true);
    await expect(form.save("Films")).resolves.toBe(false);
    saving.answer({ detail: "Refused" }, { status: 400 });
    await expect(saved).resolves.toBe(false);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

it("drops a custom value's movie criteria from a set of shows, which nothing requests", async () => {
  mockFetchRoutes({
    "/api/collections/defaults": {},
    "/api/collections/capabilities": collectionCapabilities({ arr: false }),
  });
  const value = { name: "Heroes", criteria: { movie: anything, show: anything } };
  const form = await setForm(generator({ library_ids: ["shows"], custom_values: [value] }));
  form.dropUnoffered();
  expect(form.generator?.custom_values[0]?.criteria).toEqual({ show: anything });
  expect(form.arr).toBeNull();
});

it("offers nothing to split by until its libraries' capabilities load", () => {
  mockFetchRoutes({});
  expect(
    construct(
      () =>
        new CollectionGroupForm(
          () => libraries,
          () => [],
        ),
    ).dimensions,
  ).toEqual([]);
});
