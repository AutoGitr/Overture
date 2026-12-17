import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { expect, it, vi } from "vitest";
import JobResultsList from "../../../../lib/components/operations/JobResultsList.svelte";

const row = createRawSnippet((finding: () => unknown) => ({
  render: () => `<p>Finding ${String(finding())}</p>`,
}));

function renderList(overrides: Record<string, unknown> = {}) {
  const findings = { loading: false, loadError: "", retry: vi.fn() };
  const view = render(JobResultsList, {
    rows: [],
    total: 0,
    itemSize: 40,
    noun: "findings",
    subtitle: "Checked findings are fixed",
    emptyLabel: "No issues found",
    showEmpty: false,
    selectedCount: 0,
    hiddenSelectedCount: 0,
    actionableCount: 0,
    groups: [],
    running: false,
    findings,
    onSelectAll: vi.fn(),
    onToggleGroup: vi.fn(),
    row,
    ...overrides,
  });
  return { ...view, findings };
}

it("says why it lists nothing", async () => {
  const { rerender, findings } = renderList();
  expect(screen.getByText("Nothing found yet")).toBeInTheDocument();

  await rerender({ showEmpty: true });
  expect(screen.getByText("No issues found")).toBeInTheDocument();

  await rerender({ findings: { ...findings, loading: true } });
  expect(screen.getByText("Loading results...")).toBeInTheDocument();

  await rerender({ findings, total: 3 });
  expect(screen.getByText("All findings are hidden by the filters above.")).toBeInTheDocument();
});

it("offers to read findings that could not be loaded again", async () => {
  const retry = vi.fn();
  renderList({ showEmpty: true, findings: { loading: false, loadError: "Away", retry } });
  expect(screen.queryByText("No issues found")).toBeNull();
  expect(screen.getByText("Away")).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
  expect(retry).toHaveBeenCalled();
});
