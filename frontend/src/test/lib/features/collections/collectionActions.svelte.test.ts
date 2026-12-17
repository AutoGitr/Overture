import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { listCollectionsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { CollectionActions } from "../../../../lib/features/collections/collectionActions.svelte";
import { findCachedCollection } from "../../../../lib/rest/cache";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { asset, collection } from "../../../helpers/fixtures";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { settleConfirmation, toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

const saga = collection({ id: 12, title: "Saga" });
const options = {
  forget: { count: 1, unavailable: null },
  delete_file: { count: 0, unavailable: "Overture keeps no file" },
  delete_from_server: { count: 1, unavailable: null },
};
const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

function actionsFor() {
  return construct(() => new CollectionActions(() => saga));
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
  queryClient.setQueryData(listCollectionsOptions().queryKey, [saga]);
});

afterEach(() => queryClient.clear());

describe("collection art", () => {
  it("removes all of it at once, as chosen", async () => {
    const { calls } = mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/collections/12/art": {},
    });
    const actions = actionsFor();
    const clearing = actions.clearArt("all");
    const asked = await settleConfirmation(["forget", "delete_from_server"]);
    await clearing;
    expect(asked.title).toBe("Remove its art?");
    expect(calls[0]?.init.body).toBe(JSON.stringify({ asset: "art", collection_ids: [12] }));
    expect(calls[1]?.url).toContain("/api/collections/12/art?");
    expect(toastMessages()).toEqual([
      "Removed its art: forgot the selection and deleted the media server's copies.",
    ]);
  });

  it("changes nothing when the removal is cancelled", async () => {
    const { calls } = mockFetchRoutes({ "/api/art/removal-options": options });
    const clearing = actionsFor().clearArt("poster");
    await settleConfirmation(null);
    await clearing;
    expect(calls).toHaveLength(1);
    expect(toastMessages()).toEqual([]);
  });

  it("reports a refused removal and ignores a second one while it runs", async () => {
    const removal = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/collections/12/art/poster": removal.route,
    });
    const actions = actionsFor();
    const clearing = actions.clearArt("poster");
    await settleConfirmation(["forget"]);
    await expect.poll(() => actions.clearingArt).toBe(true);
    await actions.clearArt("background");
    removal.answer({ detail: "Refused" }, { status: 400 });
    await clearing;
    expect(calls).toHaveLength(2);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("a collection theme", () => {
  it("keeps the choice of an inactive collection, which downloads nothing yet", async () => {
    const theme = asset("theme", { youtube_id: "abc123_DEF0", status: "partial" });
    mockFetchRoutes({ "/api/collections/12/theme": { job_id: null, theme } });
    await expect(actionsFor().selectTheme("abc123_DEF0")).resolves.toBe(true);
    expect(findCachedCollection(12)?.assets.theme.youtube_id).toBe("abc123_DEF0");
  });

  it("holds other theme changes and names the video while one is sent", async () => {
    const choice = heldRoute();
    const { calls } = mockFetchRoutes({ "/api/collections/12/theme": choice.route });
    const actions = actionsFor();
    expect(actions.uploadingVideoId).toBeNull();
    expect(actions.uploadProgressLabel).toBe("");
    const selecting = actions.selectTheme("abc123_DEF0");
    await expect.poll(() => actions.uploadingVideoId).toBe("abc123_DEF0");
    await expect(actions.selectTheme("other_video")).resolves.toBe(false);
    await actions.clearTheme();
    choice.answer({ detail: "Refused" }, { status: 400 });
    await expect(selecting).resolves.toBe(false);
    expect(calls).toHaveLength(1);
  });

  it("stays when the removal is cancelled or refused", async () => {
    mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/collections/12/theme": refused,
    });
    const actions = actionsFor();
    let clearing = actions.clearTheme();
    await settleConfirmation(null);
    await clearing;
    expect(toastMessages()).toEqual([]);

    clearing = actions.clearTheme();
    await settleConfirmation(["forget"]);
    await clearing;
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

it("sends one monitoring change at a time", async () => {
  const change = heldRoute();
  const { calls } = mockFetchRoutes({ "/api/collections/12/monitored": change.route });
  const actions = actionsFor();
  const toggling = actions.toggleMonitored();
  await expect.poll(() => actions.monitoring).toBe(true);
  await actions.toggleMonitored();
  change.answer({ monitored: true });
  await toggling;
  expect(calls).toHaveLength(1);
  expect(findCachedCollection(12)?.monitored).toBe(true);
});
