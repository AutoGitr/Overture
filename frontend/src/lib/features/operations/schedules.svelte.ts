import { createMutation, createQuery } from "@tanstack/svelte-query";
import { SvelteSet } from "svelte/reactivity";
import {
  createScheduleMutation,
  deleteScheduleMutation,
  listSchedulesOptions,
  runScheduleMutation,
  updateScheduleMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  AssetsScheduleWrite,
  ScheduleRead,
  ScheduleRunSummary,
  SyncScheduleWrite,
} from "../../../generated/rest/types.gen";
import { confirmAction, createNotifier } from "../../stores/notificationState.svelte";
import { formatDuration, formatInstant } from "../../utils/popupFormat";

/** The operation a schedule runs. */
type ScheduleKind = ScheduleRead["kind"];

/** A saved schedule of one kind. */
export type ScheduleOf<K extends ScheduleKind> = Extract<ScheduleRead, { kind: K }>;

/** What a schedule runs, and its options. */
type ScheduleSettings =
  Pick<AssetsScheduleWrite, "kind" | "config"> | Pick<SyncScheduleWrite, "kind" | "config">;

/** What a saved schedule runs, as a write sends it back. */
function settingsOf(schedule: ScheduleRead): ScheduleSettings {
  return schedule.kind === "sync"
    ? { kind: "sync", config: schedule.config }
    : { kind: "assets", config: schedule.config };
}

/** The tab's form, which holds what its schedules run. */
type ScheduleForm<K extends ScheduleKind> = {
  kind: K;
  /** Whether the tab is open, which reads the schedules. */
  isActive: () => boolean;
  /** When a new schedule runs, until the user chooses. */
  cronExpression: string;
  /** Why the form's choices cannot be a schedule; `null` when they can. */
  blocker: () => string | null;
  /** The form's choices, as a schedule saves them. */
  settings: () => ScheduleSettings;
  /** Load a saved schedule's options into the form, to edit them. */
  load: (schedule: ScheduleOf<K>) => void;
};

/** Format a schedule date on the browser's clock, or a placeholder when unset. */
export function formatScheduleDate(value: string | null | undefined): string {
  return value ? formatInstant(value) : "Not scheduled";
}

/** What a schedule's last run did: "41s, 12 queued, 1 failed" or "Failed after 3s". */
export function formatRunSummary(summary: ScheduleRunSummary): string {
  const duration = formatDuration(summary.duration_seconds);
  const counts = Object.entries(summary.counts).map(([name, count]) => `${count} ${name}`);
  const failed = duration ? `failed after ${duration}` : "failed";
  const parts = [summary.failed ? failed : duration, ...counts];
  const text = parts.filter(Boolean).join(", ") || "nothing to do";
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * The saved schedules of one operation, and the form that names and times one.
 *
 * What a schedule runs stays in the operation tab's own form. The server
 * announces every change to the schedules, which reads the list again.
 * Create it during component initialisation.
 */
export class ScheduleController<K extends ScheduleKind> {
  name = $state("");
  cronExpression = $state("");
  #editingId = $state<number | null>(null);
  expandedIds = new SvelteSet<number>();

  private readonly form: ScheduleForm<K>;
  private readonly feedback = createNotifier();

  readonly list;
  private readonly createRequest = createMutation(() => createScheduleMutation());
  private readonly updateRequest = createMutation(() => updateScheduleMutation());
  private readonly removeRequest = createMutation(() => deleteScheduleMutation());
  private readonly runRequest = createMutation(() => runScheduleMutation());

  constructor(form: ScheduleForm<K>) {
    this.form = form;
    this.cronExpression = form.cronExpression;
    // Reads the form at once, so it comes after it.
    this.list = createQuery(() => ({ ...listSchedulesOptions(), enabled: form.isActive() }));
  }

  readonly schedules = $derived.by(() =>
    (this.list.data ?? []).filter(
      (schedule): schedule is ScheduleOf<K> => schedule.kind === this.form.kind,
    ),
  );

  /** The schedule the form edits, while it is still listed: one deleted elsewhere is gone. */
  readonly editing = $derived(this.schedules.find(({ id }) => id === this.#editingId));

  /** Why the schedule cannot be saved yet; `null` when it can. */
  readonly blocker = $derived.by(() => {
    const blocked = this.form.blocker();
    if (blocked) return blocked;
    if (!this.name.trim()) return "Name the schedule";
    return this.cronExpression.trim() ? null : "Choose when it runs";
  });

  /** Whether a save is on its way. */
  get saving(): boolean {
    return this.createRequest.isPending || this.updateRequest.isPending;
  }

  get runPending(): boolean {
    return this.runRequest.isPending;
  }

  get removePending(): boolean {
    return this.removeRequest.isPending;
  }

  isExpanded(id: number): boolean {
    return this.expandedIds.has(id);
  }

  /**
   * Save the form as a new schedule, or update the edited one. The list's
   * checkbox alone turns a schedule on or off: a new one starts enabled, and
   * an update keeps the state the list shows.
   */
  readonly save = async () => {
    this.feedback.clear();
    const { editing } = this;
    const body = {
      ...this.form.settings(),
      name: this.name.trim(),
      enabled: editing?.enabled ?? true,
      cron_expression: this.cronExpression.trim(),
    };
    await this.feedback.attempt("Failed to save schedule", async () => {
      if (editing) {
        await this.updateRequest.mutateAsync({ body, path: { schedule_id: editing.id } });
        this.feedback.success("Schedule updated.");
      } else {
        await this.createRequest.mutateAsync({ body });
        this.feedback.success("Schedule saved.");
      }
      this.clearEdit();
    });
  };

  /** Load a saved schedule into the form, to edit it. */
  beginEdit(schedule: ScheduleOf<K>) {
    this.#editingId = schedule.id;
    this.expandedIds.add(schedule.id);
    this.name = schedule.name;
    this.cronExpression = schedule.cron_expression;
    this.form.load(schedule);
  }

  clearEdit() {
    this.#editingId = null;
    this.name = "";
  }

  /** Turn a schedule on or off; returns whether the server took the change. */
  async setEnabled(schedule: ScheduleOf<K>, enabled: boolean): Promise<boolean> {
    this.feedback.clear();
    const { id, name, cron_expression } = schedule;
    return this.feedback.attempt("Failed to update schedule", async () => {
      await this.updateRequest.mutateAsync({
        body: { ...settingsOf(schedule), name, enabled, cron_expression },
        path: { schedule_id: id },
      });
    });
  }

  async remove(schedule: ScheduleOf<K>) {
    const confirmed = await confirmAction({
      title: `Remove schedule "${schedule.name}"?`,
      message: "The saved schedule stops running and is deleted.",
      confirmLabel: "Remove",
      destructive: true,
    });
    if (!confirmed) return;
    await this.feedback.attempt("Failed to remove schedule", async () => {
      await this.removeRequest.mutateAsync({ path: { schedule_id: schedule.id } });
      this.expandedIds.delete(schedule.id);
      if (this.#editingId === schedule.id) this.clearEdit();
    });
  }

  async runNow(schedule: ScheduleOf<K>) {
    await this.feedback.attempt("Failed to run schedule", async () => {
      await this.runRequest.mutateAsync({ path: { schedule_id: schedule.id } });
      this.feedback.success(`"${schedule.name}" queued.`);
    });
  }

  toggleExpanded(id: number) {
    if (this.expandedIds.has(id)) {
      this.expandedIds.delete(id);
    } else {
      this.expandedIds.add(id);
    }
  }
}
