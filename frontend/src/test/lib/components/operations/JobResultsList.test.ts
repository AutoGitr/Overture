import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { expect, it } from "vitest";
import JobResultsList from "../../../../lib/components/operations/JobResultsList.svelte";
import { CollectingJobState } from "../../../../lib/stores/collectingJobState.svelte";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { renamerEvent } from "../../../helpers/fixtures";

const line = createRawSnippet(() => ({ render: () => "<span></span>" }));

function renderList() {
  const job = new CollectingJobState<unknown>({
    groupsOf: () => [["kind", "Kind"]],
    groupOrder: [],
  });
  render(JobResultsList, {
    job,
    itemSize: 40,
    noun: "findings",
    subtitle: "Checked findings are fixed",
    emptyLabel: "No issues found",
    dimmed: () => false,
    flagged: () => false,
    title: line,
    meta: line,
    status: line,
  });
  return job;
}

it("says why it lists nothing", async () => {
  const results = heldRoute();
  mockFetchRoutes({ "/api/job-snapshots/results/run": results.route });
  const job = renderList();
  expect(screen.getByText("Nothing found yet")).toBeInTheDocument();

  job.apply(renamerEvent("completed", { run_id: "run", finished_at: "2026-01-01T00:00:00Z" }));
  expect(await screen.findByText("Loading results...")).toBeInTheDocument();

  results.answer({ items: [] });
  expect(await screen.findByText("No issues found")).toBeInTheDocument();
});

it("says when the filters hide every finding", async () => {
  mockFetchRoutes({ "/api/job-snapshots/results/run": { items: [{}, {}, {}] } });
  const job = renderList();
  job.apply(renamerEvent("completed", { run_id: "run" }));
  expect(await screen.findByText("3 findings")).toBeInTheDocument();

  job.toggleGroup("kind");
  expect(await screen.findByText("0 of 3 findings shown")).toBeInTheDocument();
  expect(screen.getByText("All findings are hidden by the filters above.")).toBeInTheDocument();
});

it("offers to read findings that could not be loaded again", async () => {
  mockFetchRoutes({
    "/api/job-snapshots/results/run": () => Response.json({ detail: "Away" }, { status: 503 }),
  });
  const job = renderList();
  job.apply(renamerEvent("completed", { run_id: "run", finished_at: "2026-01-01T00:00:00Z" }));
  expect(await screen.findByText("Away")).toBeInTheDocument();
  expect(screen.queryByText("No issues found")).toBeNull();

  mockFetchRoutes({ "/api/job-snapshots/results/run": { items: [] } });
  await fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
  expect(await screen.findByText("No issues found")).toBeInTheDocument();
});
