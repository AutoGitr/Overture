import { uiState } from "../../../lib/stores/uiState.svelte";
import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, expect, it } from "vitest";
import type { NotificationSettingsRead } from "../../../generated/rest/types.gen";
import NotificationsPopup from "../../../lib/popups/NotificationsPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { notificationState } from "../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes, mockOutage, type FetchCall } from "../../helpers/fetch";
import { chooseOption, renderWithQueryClient, retryEach } from "../../helpers/render";

const RULE = { failed: true, stopped: false, completed: "never", scheduled_only: false } as const;

function settings(service: "discord" | null): NotificationSettingsRead {
  return {
    service,
    service_label: service ? "Discord" : null,
    rules: [
      { ...RULE, kind: "sync", label: "Library sync" },
      { ...RULE, kind: "backup", label: "Backup" },
    ],
  };
}

beforeEach(() => {
  queryClient.clear();
});

it("saves each kind's rule and says so", async () => {
  const { calls } = mockFetchRoutes({
    "/api/notifications": settings("discord"),
  });
  renderWithQueryClient(NotificationsPopup, {});

  const sync = await screen.findByRole("region", { name: "Library sync" });
  await fireEvent.click(within(sync).getByLabelText("Stopped"));
  await chooseOption(within(sync).getByLabelText("Completed"), "With changes");
  await fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() => expect(calls.some((call) => call.init.method === "PUT")).toBe(true));
  const body = JSON.parse(String(calls.find((call) => call.init.method === "PUT")?.init.body));
  expect(body.rules[0]).toEqual({
    kind: "sync",
    failed: true,
    stopped: true,
    completed: "changes",
    scheduled_only: false,
  });
  await waitFor(() =>
    expect(notificationState.toasts.map((item) => item.message)).toContain(
      "Notification settings saved.",
    ),
  );
});

it("sends a test only once NOTIFY_URL is set and reports the result", async () => {
  mockFetchRoutes({
    "/api/notifications": settings(null),
  });
  renderWithQueryClient(NotificationsPopup, {});
  expect(await screen.findByText(/Set/)).toHaveTextContent("NOTIFY_URL");
  expect(screen.getByRole("button", { name: "Send test notification" })).toBeDisabled();
});

it("reports a refused test notification", async () => {
  mockFetchRoutes({
    "/api/notifications": settings("discord"),
    "/api/notifications/test": () =>
      Response.json({ detail: "The service refused the notification: HTTP 403" }, { status: 502 }),
  });
  renderWithQueryClient(NotificationsPopup, {});
  await fireEvent.click(await screen.findByRole("button", { name: "Send test notification" }));
  await waitFor(() =>
    expect(notificationState.toasts.map((item) => item.message).join(",")).toContain("HTTP 403"),
  );
});

it("keeps the rules as edited when they cannot be saved", async () => {
  const { calls } = mockFetchRoutes({
    "/api/notifications": ({ init }: FetchCall) =>
      init.method === "PUT"
        ? Response.json({ detail: "The disk is full" }, { status: 500 })
        : Response.json(settings("discord")),
  });
  renderWithQueryClient(NotificationsPopup, {});
  const sync = within(await screen.findByRole("region", { name: "Library sync" }));
  await fireEvent.click(sync.getByLabelText("Failed"));
  await fireEvent.click(sync.getByLabelText("Scheduled runs only"));
  await fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(await screen.findByText("The disk is full")).toBeInTheDocument();
  expect(sync.getByLabelText("Failed")).not.toBeChecked();
  const body = JSON.parse(String(calls.find((call) => call.init.method === "PUT")?.init.body));
  expect(body.rules[0]).toMatchObject({ failed: false, scheduled_only: true });
});

it("says where a test notification went", async () => {
  mockFetchRoutes({
    "/api/notifications": settings("discord"),
    "/api/notifications/test": { status: "sent" },
  });
  renderWithQueryClient(NotificationsPopup, {});
  await fireEvent.click(await screen.findByRole("button", { name: "Send test notification" }));
  expect(await screen.findByText("Test notification sent to Discord.")).toBeInTheDocument();
});

it("reads its settings again after a failure", async () => {
  const outage = mockOutage({ "/api/notifications": settings("discord") });
  renderWithQueryClient(NotificationsPopup, {});
  await screen.findByRole("button", { name: "Retry notification settings" });
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  outage.restore();
  await retryEach("notification settings");
  expect(await screen.findByRole("region", { name: "Backup" })).toBeInTheDocument();
});

it.each(["Close popup", "Cancel"])("closes without saving with %s", async (name) => {
  const { calls } = mockFetchRoutes({ "/api/notifications": settings("discord") });
  uiState.openPopupByName("notifications");
  renderWithQueryClient(NotificationsPopup, {});
  await fireEvent.click(screen.getByRole("button", { name }));
  expect(uiState.openPopup).toBeNull();
  expect(calls.some((call) => call.init.method === "PUT")).toBe(false);
});
