import { fireEvent, screen, within } from "@testing-library/svelte";
import { vi } from "vitest";
import { notificationState } from "../../lib/stores/notificationState.svelte";

/**
 * Answer the open confirmation dialog, picking the `choice` labelled so first,
 * or toggling each of `toggle`, and return what it asked.
 */
export async function answerConfirmation(
  confirmed: boolean,
  choice?: string,
  toggle: string[] = [],
) {
  const request = await vi.waitFor(() => {
    const pending = notificationState.confirmRequest;
    if (!pending) throw new Error("No confirmation was requested.");
    return { ...pending };
  });
  const dialog = screen.getByRole("dialog", { name: request.title });
  if (choice) await fireEvent.click(within(dialog).getByRole("radio", { name: choice }));
  for (const name of toggle) await fireEvent.click(within(dialog).getByRole("checkbox", { name }));
  const label = confirmed ? (request.confirmLabel ?? "Confirm") : "Cancel";
  await fireEvent.click(within(dialog).getByRole("button", { name: label }));
  return request;
}

/** Settle the next confirmation without its dialog: *chosen*, or `null` to cancel; returns what it asked. */
export async function settleConfirmation(chosen: string[] | null) {
  const request = await vi.waitFor(() => {
    const pending = notificationState.confirmRequest;
    if (!pending) throw new Error("No confirmation was requested.");
    return { ...pending };
  });
  notificationState.settleConfirm(chosen);
  return request;
}

/** The messages shown as toasts, oldest first. */
export function toastMessages(): string[] {
  return notificationState.toasts.map((toast) => toast.message);
}
