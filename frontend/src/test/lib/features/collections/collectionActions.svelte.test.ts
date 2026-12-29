import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { getCollectionOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { CollectionActions } from "../../../../lib/features/collections/collectionActions.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { collectionDetail } from "../../../helpers/fixtures";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { settleConfirmation, toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

const saga = collectionDetail({ id: 12, title: "Saga" });
const options = {
  forget: { count: 1, unavailable: null },
  delete_file: { count: 0, unavailable: "Overture keeps no file" },
  delete_from_server: { count: 1, unavailable: null },
};
const detailKey = getCollectionOptions({ path: { collection_id: saga.id } }).queryKey;
const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

function actionsFor() {
  return construct(() => new CollectionActions(() => saga));
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
  queryClient.setQueryData(detailKey, saga);
});

afterEach(() => queryClient.clear());

describe("collection art", () => {
  it("removes all of it at once, as chosen", async () => {
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": options,
      "/api/assets/removal": { ids: [12], errors: {} },
    });
    const actions = actionsFor();
    const clearing = actions.clearArt("art");
    const asked = await settleConfirmation(["forget", "delete_from_server"]);
    await clearing;
    expect(asked.title).toBe("Remove its art?");
    expect(calls[0]?.init.body).toBe(JSON.stringify({ asset: "art", collection_ids: [12] }));
    expect(JSON.parse(String(calls[1]?.init.body))).toEqual({
      target: { asset: "art", collection_ids: [12] },
      removal: { forget: true, delete_file: false, delete_from_server: true },
    });
    expect(toastMessages()).toEqual([
      "Removed its art: forgot the selection and deleted the media server's copies.",
    ]);
  });

  it("changes nothing when the removal is cancelled", async () => {
    const { calls } = mockFetchRoutes({ "/api/assets/removal-options": options });
    const clearing = actionsFor().clearArt("poster");
    await settleConfirmation(null);
    await clearing;
    expect(calls).toHaveLength(1);
    expect(toastMessages()).toEqual([]);
  });

  it("reports a refused removal and ignores a second one while it runs", async () => {
    const removal = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": options,
      "/api/assets/removal": removal.route,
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
    mockFetchRoutes({ "/api/collections/12/theme": { job_id: null } });
    await expect(actionsFor().selectTheme("abc123_DEF0")).resolves.toBe(true);
    expect(downloadState.isDownloadingCollection(12)).toBe(false);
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
      "/api/assets/removal-options": options,
      "/api/assets/removal": refused,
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
  expect(queryClient.getQueryData(detailKey)?.monitored).toBe(true);
});
