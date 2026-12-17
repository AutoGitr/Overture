import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import DetailRecordActions from "../../../../lib/components/detail/DetailRecordActions.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";

it("opens the record, and toggles monitoring once at a time", async () => {
  const props = {
    monitored: true,
    monitoring: true,
    deleting: false,
    deleteLabel: "Remove",
    ontoggle: vi.fn(),
    ondelete: vi.fn(),
  };
  const { rerender } = render(DetailRecordActions, props);
  await fireEvent.click(screen.getByTitle("Open database record"));
  expect(uiState.openPopup).toBe("database");
  uiState.closePopup();

  const toggle = screen.getByTitle("Monitored - click to unmonitor");
  await fireEvent.click(toggle);
  expect(props.ontoggle).not.toHaveBeenCalled();
  await rerender({ monitoring: false });
  await fireEvent.click(toggle);
  expect(props.ontoggle).toHaveBeenCalledOnce();
});
