import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AssetsScheduleRead, ScheduleRead } from "../../../../generated/rest/types.gen";
import Schedules from "../../../../lib/components/schedules/Schedules.svelte";
import {
  ScheduleController,
  type ScheduleOf,
} from "../../../../lib/features/operations/schedules.svelte";
import { invalidateTags } from "../../../../lib/rest/cache";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { type FetchCall, mockFetchRoutes } from "../../../helpers/fetch";
import { assetsSchedule } from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { construct, renderWithQueryClient, retryEach } from "../../../helpers/render";

const { config } = assetsSchedule();

/** What the server holds, `null` when it cannot say; a refusal answers every change with its text. */
const server: { schedules: ScheduleRead[] | null; refusal: string | null } = {
  schedules: [],
  refusal: null,
};
let formBlocker = $state<string | null>(null);
const load = vi.fn<(schedule: ScheduleOf<"assets">) => void>();

/** The assets schedules, over a form that always saves the same settings. */
function assetsSchedules() {
  return new ScheduleController({
    kind: "assets",
    isActive: () => true,
    cronExpression: "0 3 * * *",
    blocker: () => formBlocker,
    settings: () => ({ kind: "assets", config }),
    load,
  });
}

/** Render the schedules panel of the assets schedules, and return its controller and requests. */
async function renderSchedules(schedules: ScheduleRead[] | null = [assetsSchedule()]) {
  server.schedules = schedules;
  const change = (answer: unknown) => () =>
    server.refusal === null
      ? Response.json(answer)
      : Response.json({ detail: server.refusal }, { status: 409 });
  const added = change(assetsSchedule({ id: 9 }));
  const list = ({ init }: FetchCall) =>
    init.method === "GET"
      ? Response.json(server.schedules, { status: server.schedules ? 200 : 403 })
      : added();
  const { calls } = mockFetchRoutes({
    "/api/schedules": list,
    "/api/schedules/5": change(assetsSchedule()),
    "/api/schedules/6": change({ status: "deleted" }),
    "/api/schedules/5/run": change({ status: "queued" }),
  });
  const controller = construct(assetsSchedules);
  const nothing = createRawSnippet<[ScheduleOf<"assets">]>(() => ({ render: () => "<i></i>" }));
  renderWithQueryClient(Schedules<"assets">, {
    controller,
    emptyMessage: "No saved schedules.",
    namePlaceholder: "Nightly assets",
    badges: nothing,
    details: nothing,
  });
  await waitFor(() => expect(controller.list.isPending).toBe(false));
  /** Every change asked of the server: its method, path and body. */
  const changes = () =>
    calls
      .filter(({ init }) => init.method !== "GET")
      .map(({ url, init }) => [
        `${init.method} ${url}`,
        init.body ? (JSON.parse(String(init.body)) as unknown) : null,
      ]);
  return { controller, changes };
}

/** What a write of the saved schedule sends back, with *fields* changed. */
function written(fields: Partial<AssetsScheduleRead> = {}) {
  return {
    kind: "assets",
    name: "Nightly",
    enabled: true,
    cron_expression: "0 4 * * *",
    config,
    ...fields,
  };
}

const messages = () => notificationState.toasts.map(({ message }) => message);

describe("Schedules", () => {
  beforeEach(() => {
    queryClient.clear();
    server.refusal = null;
    formBlocker = null;
    load.mockReset();
  });

  it("lists its own kind of schedule alone, or says there is none", async () => {
    const sync: ScheduleRead = {
      ...assetsSchedule({ id: 8, name: "Hourly sync" }),
      kind: "sync",
      config: {
        mode: "full",
        include_collections: true,
        collection_groups: null,
        collection_ids: null,
        items: true,
        library_ids: [],
        download_overturedb_art: false,
        download_themes: "off",
      },
      state: { checkpoints: {} },
    };
    await renderSchedules([sync]);
    expect(screen.getByText("No saved schedules.")).toBeInTheDocument();

    // The server announces every change to the schedules.
    server.schedules = [sync, assetsSchedule()];
    await invalidateTags(["schedules"]);
    expect(await screen.findByRole("checkbox", { name: "Nightly" })).toBeChecked();
    expect(screen.queryByText("Hourly sync")).toBeNull();
  });

  it("offers to load the list again when it fails", async () => {
    await renderSchedules(null);
    server.schedules = [assetsSchedule()];
    await retryEach("Schedules");
    expect(await screen.findByRole("checkbox", { name: "Nightly" })).toBeInTheDocument();
  });

  it("saves the form as a new schedule once it has a name and a time", async () => {
    formBlocker = "Choose a library";
    const { controller, changes } = await renderSchedules([]);
    expect(controller.blocker).toBe("Choose a library");
    formBlocker = null;
    expect(controller.blocker).toBe("Name the schedule");
    const name = screen.getByLabelText("Name");
    await fireEvent.input(name, { target: { value: " Weekly " } });
    const cron = screen.getByLabelText("Cron expression");
    expect(cron).toHaveValue("0 3 * * *");
    await fireEvent.input(cron, { target: { value: " " } });
    expect(controller.blocker).toBe("Choose when it runs");
    await fireEvent.input(cron, { target: { value: " 0 4 * * 0 " } });
    expect(controller.blocker).toBeNull();

    server.refusal = "The name is taken";
    await controller.save();
    expect(messages()).toContain("The name is taken");
    expect(name).toHaveValue(" Weekly ");

    server.refusal = null;
    await controller.save();
    expect(changes().at(-1)).toEqual([
      "POST /api/schedules",
      written({ name: "Weekly", cron_expression: "0 4 * * 0" }),
    ]);
    expect(messages()).toContain("Schedule saved.");
    expect(name).toHaveValue("");
  });

  it("edits a schedule from its pencil, keeping whether it is on", async () => {
    const saved = assetsSchedule({ enabled: false });
    const { controller, changes } = await renderSchedules([saved]);
    await fireEvent.click(screen.getByRole("button", { name: "Edit schedule" }));
    expect(screen.getByText('Editing "Nightly"')).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toHaveValue("Nightly");
    expect(screen.getByLabelText("Cron expression")).toHaveValue("0 4 * * *");
    expect(load).toHaveBeenCalledExactlyOnceWith(saved);

    await controller.save();
    expect(changes()).toEqual([["PUT /api/schedules/5", written({ enabled: false })]]);
    expect(messages()).toContain("Schedule updated.");
    expect(screen.getByText("New schedule")).toBeInTheDocument();
  });

  it("stops editing with the pencil, and when the schedule is deleted elsewhere", async () => {
    const { controller, changes } = await renderSchedules();
    await fireEvent.click(screen.getByRole("button", { name: "Edit schedule" }));
    const pencil = screen.getByRole("button", { name: "Cancel editing" });
    expect(pencil).toHaveAttribute("aria-pressed", "true");
    await fireEvent.click(pencil);
    expect(screen.getByText("New schedule")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "Edit schedule" }));
    server.schedules = [];
    await invalidateTags(["schedules"]);
    expect(await screen.findByText("New schedule")).toBeInTheDocument();
    await controller.save();
    expect(changes()).toEqual([["POST /api/schedules", written()]]);
  });

  it("turns a schedule off, or leaves its switch on when that is refused", async () => {
    const { changes } = await renderSchedules();
    const enabled = screen.getByRole("checkbox", { name: "Nightly" });
    server.refusal = "Schedule locked";
    await fireEvent.click(enabled);
    await waitFor(() => expect(messages()).toContain("Schedule locked"));
    expect(enabled).toBeChecked();

    server.refusal = null;
    await fireEvent.click(enabled);
    await waitFor(() => expect(changes()).toHaveLength(2));
    expect(changes()[1]).toEqual(["PUT /api/schedules/5", written({ enabled: false })]);
  });

  it("removes a schedule only once confirmed, ending its own edit alone", async () => {
    const { controller, changes } = await renderSchedules([
      assetsSchedule(),
      assetsSchedule({ id: 6, name: "Weekly" }),
    ]);
    await fireEvent.click(screen.getAllByRole("button", { name: "Edit schedule" })[0]!);
    const [remove, removeOther] = screen.getAllByRole("button", { name: "Remove schedule" });

    await fireEvent.click(remove!);
    expect((await answerConfirmation(false)).title).toBe('Remove schedule "Nightly"?');
    expect(changes()).toEqual([]);

    await fireEvent.click(removeOther!);
    await answerConfirmation(true);
    await waitFor(() => expect(changes()).toEqual([["DELETE /api/schedules/6", null]]));
    expect(controller.editing?.id).toBe(5);

    server.refusal = "Schedule is running";
    await fireEvent.click(remove!);
    await answerConfirmation(true);
    await waitFor(() => expect(messages()).toContain("Schedule is running"));
    expect(controller.editing).toBeDefined();

    server.refusal = null;
    await fireEvent.click(remove!);
    await answerConfirmation(true);
    await waitFor(() => expect(controller.editing).toBeUndefined());
    expect(changes().at(-1)).toEqual(["DELETE /api/schedules/5", null]);
  });

  it("queues a schedule to run now and says so", async () => {
    const { changes } = await renderSchedules();
    const run = screen.getByRole("button", { name: "Run schedule" });
    await fireEvent.click(run);
    await waitFor(() => expect(messages()).toContain('"Nightly" queued.'));
    expect(changes()).toEqual([["POST /api/schedules/5/run", null]]);

    server.refusal = "Schedules are stopping";
    await fireEvent.click(run);
    await waitFor(() => expect(messages()).toContain("Schedules are stopping"));
  });

  it.each([
    [{ run_status: "queued", waiting_for: "Sync" }, "Queued behind Sync"],
    [{ run_status: "queued" }, "Queued"],
    [{ run_status: "waiting", waiting_for: "asset scan" }, "Waiting for asset scan"],
    [{ run_status: "waiting" }, "Waiting for a busy job"],
    [{ run_status: "running" }, "Running"],
  ] as [Partial<AssetsScheduleRead>, string][])("says what a run does: %o", async (run, says) => {
    await renderSchedules([assetsSchedule(run)]);
    expect(screen.getByRole("status")).toHaveTextContent(says);
    // A running schedule is not queued to run again behind itself.
    expect(screen.getByRole("button", { name: "Run schedule" })).toHaveProperty(
      "disabled",
      run.run_status === "running",
    );
  });

  it("opens several schedules at a time, each naming its last run", async () => {
    const lastRun = {
      last_run_at: "2026-09-19T10:00:00Z",
      last_run: { duration_seconds: 41, counts: { queued: 12 }, failed: false },
    };
    await renderSchedules([assetsSchedule(lastRun), assetsSchedule({ id: 6, name: "Weekly" })]);
    const [nightly, weekly] = screen.getAllByRole("button", { name: / · Next: / });
    expect(nightly).toHaveAccessibleName(/Last run: .* · Result: 41s, 12 queued$/);
    await fireEvent.click(nightly!);
    await fireEvent.click(weekly!);
    await fireEvent.click(weekly!);
    expect(nightly).toHaveAttribute("aria-expanded", "true");
    expect(weekly).toHaveAttribute("aria-expanded", "false");
  });
});
