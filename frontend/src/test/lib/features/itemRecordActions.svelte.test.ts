import { navigate, route } from "../../../lib/router/routes";
import { beforeEach, describe, expect, it } from "vitest";
import type { MediaItemRead } from "../../../generated/rest/types.gen";
import { ItemRecordActions } from "../../../lib/features/itemRecordActions.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { downloadState } from "../../../lib/stores/downloadState.svelte";
import { notificationState } from "../../../lib/stores/notificationState.svelte";
import { heldRoute, mockFetchRoutes, type FetchCall } from "../../helpers/fetch";
import { mediaItem } from "../../helpers/fixtures";
import { settleConfirmation, toastMessages } from "../../helpers/notifications";
import { construct } from "../../helpers/render";

const show = mediaItem({
  id: 7,
  title: "Severance",
  media_type: "show",
  copies: [{ server_id: 1, server_item_id: "70", library_id: "1:shows" }],
});
const options = {
  forget: { count: 1, unavailable: null },
  delete_file: { count: 1, unavailable: null },
  delete_from_server: { count: 1, unavailable: null },
};
const removed = { ids: [7], errors: {} };
const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

function actionsFor(item: MediaItemRead | null = show) {
  return construct(() => new ItemRecordActions(() => item));
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("does nothing while no item is shown", async () => {
  const { calls } = mockFetchRoutes({});
  const actions = actionsFor(null);
  await actions.clearArt("poster");
  await actions.clearTheme();
  await actions.toggleMonitored();
  await actions.delete();
  expect(actions.themeBusy).toBe(false);
  expect(calls).toEqual([]);
  expect(notificationState.confirmRequest).toBeNull();
});

describe("removing art", () => {
  it.each([
    { tab: "season_poster", seasonId: null, what: "every season poster", files: "files" },
    { tab: "season_poster", seasonId: 3, what: "the season poster", files: "file" },
    { tab: "background", seasonId: null, what: "the background", files: "file" },
    { tab: "art", seasonId: null, what: "all of its art", files: "files" },
  ] as const)("names $what and removes it alone", async ({ tab, seasonId, what, files }) => {
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": options,
      "/api/assets/removal": removed,
    });
    const clearing = actionsFor().clearArt(tab, seasonId);
    const asked = await settleConfirmation(["forget", "delete_file"]);
    await clearing;
    expect(asked.title).toBe(`Remove ${what}?`);
    expect(JSON.parse(String(calls[1]?.init.body))).toMatchObject({
      target: { asset: tab, item_ids: [7], season_id: seasonId },
    });
    expect(toastMessages()).toEqual([
      `Removed ${what}: forgot the selection and deleted the local ${files}.`,
    ]);
  });

  it("removes nothing when cancelled, and one thing at a time", async () => {
    const removal = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": options,
      "/api/assets/removal": removal.route,
    });
    const actions = actionsFor();
    let clearing = actions.clearArt("poster");
    await settleConfirmation(null);
    await clearing;
    expect(calls).toHaveLength(1);

    clearing = actions.clearArt("art");
    await settleConfirmation(["forget"]);
    await expect.poll(() => actions.clearingArt).toBe(true);
    await actions.clearArt("poster");
    removal.answer({ detail: "Refused" }, { status: 400 });
    await clearing;
    expect(calls).toHaveLength(3);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("removing the theme", () => {
  it("removes it once confirmed, and nothing when cancelled", async () => {
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": options,
      "/api/assets/removal": removed,
    });
    const actions = actionsFor();
    let clearing = actions.clearTheme();
    await settleConfirmation(null);
    await clearing;
    expect(calls).toHaveLength(1);

    clearing = actions.clearTheme();
    await settleConfirmation(["delete_from_server"]);
    await clearing;
    expect(toastMessages()).toEqual(["Removed the theme: deleted the media server's copy."]);
  });

  it("waits for the theme's download to end", async () => {
    const { calls } = mockFetchRoutes({});
    downloadState.trackQueued("theme-7", { asset: "theme", media_item_id: 70 });
    const actions = actionsFor({ ...show, id: 70 });
    expect(actions.themeBusy).toBe(true);
    await actions.clearTheme();
    expect(calls).toEqual([]);
  });
});

describe("removing the item", () => {
  it("keeps it when cancelled", async () => {
    const { calls } = mockFetchRoutes({});
    const deleting = actionsFor().delete();
    const asked = await settleConfirmation(null);
    await deleting;
    expect(asked.title).toBe("Remove Severance from Overture?");
    expect(calls).toEqual([]);
  });

  it("returns to the library it was in", async () => {
    await navigate("/movies", { replace: true });
    mockFetchRoutes({ "/api/library/items/removal": { item_ids: [7] } });
    const deleting = actionsFor().delete();
    await settleConfirmation(["confirm"]);
    await deleting;
    await expect.poll(() => route.pathname).toBe("/shows");
  });

  it("reports a refusal", async () => {
    mockFetchRoutes({ "/api/library/items/removal": refused });
    const actions = actionsFor();
    const deleting = actions.delete();
    await settleConfirmation(["confirm"]);
    await deleting;
    expect(actions.deleting).toBe(false);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

it("stops and starts monitoring with the server's answer", async () => {
  const { calls } = mockFetchRoutes({
    "/api/library/items": ({ init }: FetchCall) => Response.json(JSON.parse(String(init.body))),
  });
  await actionsFor().toggleMonitored();
  await actionsFor({ ...show, monitored: false }).toggleMonitored();
  expect(calls.map((call) => call.init.body)).toEqual([
    JSON.stringify({ item_ids: [7], monitored: !show.monitored }),
    JSON.stringify({ item_ids: [7], monitored: true }),
  ]);
  expect(toastMessages()).toEqual([]);
});

it("says so when the title to monitor is gone", async () => {
  mockFetchRoutes({ "/api/library/items": { item_ids: [], monitored: false } });
  await actionsFor().toggleMonitored();
  expect(toastMessages()).toEqual(["Severance is no longer in Overture."]);
});
