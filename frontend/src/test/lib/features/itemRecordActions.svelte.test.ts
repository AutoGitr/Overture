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
  await actions.clearAllArt();
  await actions.clearTheme();
  await actions.toggleMonitored();
  await actions.delete();
  expect(actions.themeBusy).toBe(false);
  expect(calls).toEqual([]);
  expect(notificationState.confirmRequest).toBeNull();
});

describe("removing art", () => {
  it.each([
    { tab: "seasons", seasonId: null, what: "every season poster" },
    { tab: "seasons", seasonId: 3, what: "the season poster" },
    { tab: "background", seasonId: null, what: "the background" },
  ] as const)("names $what and removes it alone", async ({ tab, seasonId, what }) => {
    const artType = tab === "seasons" ? "season_poster" : tab;
    const { calls } = mockFetchRoutes({
      "/api/art/removal-options": options,
      [`/api/library/items/7/art/${artType}`]: {},
    });
    const clearing = actionsFor().clearArt(tab, seasonId);
    const asked = await settleConfirmation(["forget", "delete_file"]);
    await clearing;
    expect(asked.title).toBe(`Remove ${what}?`);
    expect(calls[1]?.url.includes("season_id=3")).toBe(seasonId === 3);
    expect(toastMessages()).toEqual([
      `Removed ${what}: forgot the selection and deleted the local file.`,
    ]);
  });

  it("removes all of it at once", async () => {
    mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/library/items/7/art": {},
    });
    const clearing = actionsFor().clearAllArt();
    await settleConfirmation(["delete_file"]);
    await clearing;
    expect(toastMessages()).toEqual(["Removed all of its art: deleted the local files."]);
  });

  it("removes nothing when cancelled, and one thing at a time", async () => {
    const removal = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/library/items/7/art": removal.route,
    });
    const actions = actionsFor();
    let clearing = actions.clearArt("poster");
    await settleConfirmation(null);
    await clearing;
    clearing = actions.clearAllArt();
    await settleConfirmation(null);
    await clearing;
    expect(calls).toHaveLength(2);

    clearing = actions.clearAllArt();
    await settleConfirmation(["forget"]);
    await expect.poll(() => actions.clearingArt).toBe(true);
    await actions.clearArt("poster");
    await actions.clearAllArt();
    removal.answer({ detail: "Refused" }, { status: 400 });
    await clearing;
    expect(calls).toHaveLength(4);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("removing the theme", () => {
  it("removes it once confirmed, and nothing when cancelled", async () => {
    const { calls } = mockFetchRoutes({
      "/api/art/removal-options": options,
      "/api/library/items/7/theme": {},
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
    downloadState.trackQueuedItemJob({ jobId: "theme-7", mediaItemId: 70, jobType: "theme" });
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

  it("reports a refusal", async () => {
    mockFetchRoutes({ "/api/library/items/7": refused });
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
    "/api/library/items/7/monitored": ({ init }: FetchCall) =>
      Response.json(JSON.parse(String(init.body))),
  });
  await actionsFor().toggleMonitored();
  await actionsFor({ ...show, monitored: false }).toggleMonitored();
  expect(calls.map((call) => call.init.body)).toEqual([
    JSON.stringify({ monitored: !show.monitored }),
    JSON.stringify({ monitored: true }),
  ]);
});
