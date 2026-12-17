import { uiState } from "../../../lib/stores/uiState.svelte";
import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getBackupScheduleOptions,
  listBackupsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import BackupPopup from "../../../lib/popups/BackupPopup.svelte";
import { invalidateTags } from "../../../lib/rest/cache";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError } from "../../../lib/rest/transport";
import { backupState } from "../../../lib/stores/jobStates.svelte";
import { renderWithQueryClient } from "../../helpers/render";

const { getBackupSchedule, listBackups, updateBackupSchedule, createBackup } = vi.hoisted(() => ({
  getBackupSchedule: vi.fn(),
  listBackups: vi.fn(),
  updateBackupSchedule: vi.fn(),
  createBackup: vi.fn(),
}));
vi.mock("../../../generated/rest/sdk.gen", () => ({
  getBackupSchedule,
  listBackups,
  updateBackupSchedule,
  createBackup,
}));
const schedule = {
  enabled: true,
  cron_expression: "0 4 * * *",
  retention: { latest: 2, daily: 7, weekly: 4, monthly: 6, upgrades: 3 },
  next_run: null,
  updated_at: null,
};
const backups = {
  directory: "/config/backups",
  backups: [
    { filename: "overture-backup.zip", size_bytes: 2048, created_at: "2026-09-04T10:00:00Z" },
  ],
};

describe("BackupPopup", () => {
  beforeEach(() => {
    queryClient.clear();
    backupState.reset();
    getBackupSchedule.mockResolvedValue(schedule);
    listBackups.mockResolvedValue(backups);
    updateBackupSchedule.mockResolvedValue(schedule);
    createBackup.mockResolvedValue({ filename: "overture-backup.zip", removed: [] });
  });

  it("keeps the schedule locked until a failed read is successfully retried", async () => {
    getBackupSchedule.mockRejectedValue(new ApiError("Schedule unavailable", 403));
    renderWithQueryClient(BackupPopup);
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();
    expect(await screen.findByRole("alert")).toHaveTextContent("Schedule unavailable");
    // Nothing to edit until the schedule is read.
    expect(screen.queryByLabelText("Cron expression")).toBeNull();
    getBackupSchedule.mockResolvedValue(schedule);
    await fireEvent.click(screen.getByRole("button", { name: "Retry backup schedule" }));
    await waitFor(() => expect(screen.getByLabelText("Cron expression")).toHaveValue("0 4 * * *"));
    // The server reads the expression on its own clock, which the field names.
    expect(
      screen.getByText("Its times are in the server's time zone, UTC (TZ)."),
    ).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText("Cron expression"), {
      target: { value: "0 6 * * *" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() =>
      expect(updateBackupSchedule).toHaveBeenCalledWith({
        body: {
          enabled: true,
          cron_expression: "0 6 * * *",
          retention: { latest: 2, daily: 7, weekly: 4, monthly: 6, upgrades: 3 },
        },
        throwOnError: true,
      }),
    );
  });

  it("saves how many latest, daily, weekly, monthly and upgrade backups to keep", async () => {
    renderWithQueryClient(BackupPopup);
    const monthly = await screen.findByRole("spinbutton", { name: "Monthly" });
    expect(screen.getByRole("spinbutton", { name: "Latest" })).toHaveValue(2);
    await fireEvent.input(monthly, { target: { value: "12" } });
    await fireEvent.input(screen.getByRole("spinbutton", { name: "Weekly" }), {
      target: { value: "0" },
    });
    await fireEvent.input(screen.getByRole("spinbutton", { name: "Upgrades" }), {
      target: { value: "5" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() =>
      expect(updateBackupSchedule).toHaveBeenCalledWith({
        body: {
          enabled: true,
          cron_expression: "0 4 * * *",
          retention: { latest: 2, daily: 7, weekly: 0, monthly: 12, upgrades: 5 },
        },
        throwOnError: true,
      }),
    );
  });

  it("reports an unavailable backup list and retries to a genuine empty result", async () => {
    listBackups.mockRejectedValue(new ApiError("Backups unavailable", 403));
    renderWithQueryClient(BackupPopup);
    expect(await screen.findByRole("alert")).toHaveTextContent("Backups unavailable");
    expect(screen.queryByText("No backups yet.")).not.toBeInTheDocument();
    listBackups.mockResolvedValue({ directory: "/config/backups", backups: [] });
    await fireEvent.click(screen.getByRole("button", { name: "Retry backups" }));
    expect(await screen.findByText("No backups yet.")).toBeInTheDocument();
  });

  it("preserves the backup list and schedule draft through background refresh failures", async () => {
    queryClient.setQueryData(getBackupScheduleOptions().queryKey, schedule);
    queryClient.setQueryData(listBackupsOptions().queryKey, backups);
    renderWithQueryClient(BackupPopup);
    await fireEvent.input(screen.getByLabelText("Cron expression"), {
      target: { value: "0 6 * * *" },
    });
    listBackups.mockRejectedValue(new ApiError("Backups unavailable", 403));
    await invalidateTags(["backups"]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Showing last loaded data.");
    expect(screen.getByText("overture-backup.zip")).toBeVisible();
    expect(screen.getByLabelText("Cron expression")).toHaveValue("0 6 * * *");
    listBackups.mockResolvedValue(backups);
    await fireEvent.click(screen.getByRole("button", { name: "Retry backups" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("keeps the schedule editable through a failed refresh, and its next run to the saved cron", async () => {
    queryClient.setQueryData(getBackupScheduleOptions().queryKey, {
      ...schedule,
      next_run: "2026-09-05T04:00:00Z",
    });
    renderWithQueryClient(BackupPopup);
    expect(screen.getByText(/^Next run:/)).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText("Cron expression"), {
      target: { value: "0 6 * * *" },
    });
    expect(screen.getByText("Next run will be shown after saving.")).toBeInTheDocument();

    getBackupSchedule.mockRejectedValue(new ApiError("Schedule unavailable", 403));
    await queryClient.refetchQueries({ queryKey: getBackupScheduleOptions().queryKey });
    expect(await screen.findByRole("alert")).toHaveTextContent("Showing last loaded data.");

    expect(screen.getByLabelText("Cron expression")).toHaveValue("0 6 * * *");
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeEnabled();
  });

  it("reports a backup failure safely and permits an explicit retry", async () => {
    createBackup.mockRejectedValueOnce(new ApiError("Backups are unavailable", 503));
    renderWithQueryClient(BackupPopup);
    await fireEvent.click(screen.getByRole("button", { name: "Back up now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Backups are unavailable");
    await fireEvent.click(screen.getByRole("button", { name: "Back up now" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved overture-backup.zip.");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("BackupPopup retention feedback", () => {
  beforeEach(() => {
    queryClient.clear();
    backupState.reset();
    getBackupSchedule.mockResolvedValue(schedule);
    listBackups.mockResolvedValue(backups);
  });

  it("says which backups the retention removed and where backups are saved", async () => {
    createBackup.mockResolvedValue({ filename: "overture_new.db", removed: ["overture_old.db"] });
    renderWithQueryClient(BackupPopup);
    expect(await screen.findByText("/config/backups")).toBeVisible();
    await fireEvent.click(screen.getByRole("button", { name: "Back up now" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Saved overture_new.db. Retention removed overture_old.db.",
    );
  });

  it("refreshes the backup list after saving, because saving applies the retention", async () => {
    updateBackupSchedule.mockResolvedValue(schedule);
    renderWithQueryClient(BackupPopup);
    await screen.findByText("overture-backup.zip");
    listBackups.mockClear();
    await fireEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    await waitFor(() => expect(listBackups).toHaveBeenCalled());
  });

  it("saves the schedule turned off, or says why it could not", async () => {
    updateBackupSchedule.mockRejectedValueOnce(new ApiError("The disk is full", 500));
    renderWithQueryClient(BackupPopup);
    await fireEvent.click(await screen.findByLabelText("Enable scheduled backups"));
    expect(screen.getByText("Schedule is disabled.")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(await screen.findByText("The disk is full")).toBeInTheDocument();
    expect(screen.getByLabelText("Enable scheduled backups")).not.toBeChecked();

    updateBackupSchedule.mockResolvedValue({ ...schedule, enabled: false });
    await fireEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(await screen.findByText("Backup schedule saved.")).toBeInTheDocument();
    expect(updateBackupSchedule).toHaveBeenLastCalledWith(
      expect.objectContaining({ body: expect.objectContaining({ enabled: false }) }),
    );
  });

  it("says a backup is being made once it takes a while", async () => {
    createBackup.mockReturnValue(new Promise(() => {}));
    renderWithQueryClient(BackupPopup);
    await fireEvent.click(screen.getByRole("button", { name: "Back up now" }));
    expect(await screen.findByRole("button", { name: "Backing up..." })).toBeDisabled();
  });

  it.each(["Close popup", "Close"])("closes with %s", async (name) => {
    uiState.openPopupByName("backup");
    renderWithQueryClient(BackupPopup);
    await fireEvent.click(screen.getByRole("button", { name }));
    expect(uiState.openPopup).toBeNull();
  });
});
