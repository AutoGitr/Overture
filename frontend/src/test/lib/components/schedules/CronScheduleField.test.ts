import { fireEvent, render, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CronScheduleField from "../../../../lib/components/schedules/CronScheduleField.svelte";
import { serverZone } from "../../../../lib/stores/serverZone.svelte";

describe("CronScheduleField", () => {
  beforeEach(() => {
    serverZone.current = null;
  });

  it("names the time zone its times are in once the server has told it", async () => {
    const { rerender } = render(CronScheduleField, { value: "0 4 * * *", onchange: vi.fn() });
    expect(screen.queryByText(/time zone/)).toBeNull();

    serverZone.current = "Europe/Stockholm";
    await rerender({});

    expect(screen.getByText(/server's time zone, Europe\/Stockholm/)).toBeInTheDocument();
  });

  it("takes an expression as typed or as a preset fills it", async () => {
    const onchange = vi.fn();
    render(CronScheduleField, {
      value: "0 4 * * *",
      onchange,
      presets: [{ label: "Hourly", value: "0 * * * *" }],
    });

    await fireEvent.input(screen.getByLabelText("Cron expression"), {
      target: { value: "5 4 * * *" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Hourly" }));

    expect(onchange.mock.calls).toEqual([["5 4 * * *"], ["0 * * * *"]]);
  });
});
