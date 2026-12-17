import { uiState } from "../../../lib/stores/uiState.svelte";
import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, expect, it, afterEach, vi } from "vitest";
import ApiKeysPopup from "../../../lib/popups/ApiKeysPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { mockFetchRoutes, mockOutage } from "../../helpers/fetch";
import { answerConfirmation } from "../../helpers/notifications";
import { renderWithQueryClient, retryEach } from "../../helpers/render";

const HOMEPAGE = { id: 1, name: "Homepage", created_at: "2026-11-01T10:00:00Z" };

beforeEach(() => {
  queryClient.clear();
});

function renderCard() {
  const result = mockFetchRoutes({
    "/api/auth/api-keys": ({ init }: { init: RequestInit }) =>
      Response.json(
        init.method === "POST"
          ? {
              id: 2,
              name: "Script",
              created_at: "2026-11-02T10:00:00Z",
              key: "s3cret",
            }
          : [HOMEPAGE],
      ),
    "/api/auth/api-keys/1": { status: "deleted" },
  });
  renderWithQueryClient(ApiKeysPopup, {});
  return result;
}

it("shows a new key once and lists it by name", async () => {
  const { calls } = renderCard();
  await screen.findByText("Homepage");

  await fireEvent.input(screen.getByLabelText("New API key name"), { target: { value: "Script" } });
  await fireEvent.click(screen.getByRole("button", { name: "Create" }));

  expect(await screen.findByDisplayValue("s3cret")).toHaveAttribute("readonly");
  const list = screen.getByRole("list", { name: "API keys" });
  expect(within(list).getByText("Script")).toBeInTheDocument();
  expect(calls.find((call) => call.init.method === "POST")?.init.body).toBe(
    JSON.stringify({ name: "Script" }),
  );
  // The list came from the response, not a second request.
  expect(calls.filter((call) => !call.init.method || call.init.method === "GET")).toHaveLength(1);
});

it("revokes a key only once confirmed", async () => {
  const { calls } = renderCard();
  await fireEvent.click(await screen.findByRole("button", { name: "Revoke Homepage" }));
  await answerConfirmation(false);
  expect(calls.some((call) => call.init.method === "DELETE")).toBe(false);

  await fireEvent.click(screen.getByRole("button", { name: "Revoke Homepage" }));
  await answerConfirmation(true);

  await waitFor(() => expect(screen.queryByText("Homepage")).not.toBeInTheDocument());
  expect(calls.find((call) => call.init.method === "DELETE")?.url).toContain(
    "/api/auth/api-keys/1",
  );
});

afterEach(() => vi.unstubAllGlobals());

async function createKey() {
  await fireEvent.input(screen.getByLabelText("New API key name"), { target: { value: "Script" } });
  await fireEvent.click(screen.getByRole("button", { name: "Create" }));
}

it("copies a new key where the browser allows it, and forgets it once revoked", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("navigator", Object.assign(Object.create(navigator), { clipboard: { writeText } }));
  mockFetchRoutes({
    "/api/auth/api-keys": ({ init }: { init: RequestInit }) =>
      Response.json(init.method === "POST" ? { ...HOMEPAGE, name: "Script", key: "s3cret" } : []),
    "/api/auth/api-keys/1": { status: "deleted" },
  });
  renderWithQueryClient(ApiKeysPopup, {});
  await createKey();

  const field = await screen.findByDisplayValue<HTMLInputElement>("s3cret");
  await fireEvent.focus(field);
  expect(field.selectionEnd).toBe("s3cret".length);
  await fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(await screen.findByText("API key copied.")).toBeInTheDocument();
  writeText.mockRejectedValue(new Error("Not allowed"));
  await fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  expect(await screen.findByText("Not allowed")).toBeInTheDocument();

  await fireEvent.click(screen.getByRole("button", { name: "Revoke Script" }));
  await answerConfirmation(true);
  await waitFor(() => expect(screen.queryByDisplayValue("s3cret")).toBeNull());
});

it("says why a key could not be created or revoked", async () => {
  mockFetchRoutes({
    "/api/auth/api-keys": ({ init }: { init: RequestInit }) =>
      init.method === "POST"
        ? Response.json({ detail: "Name taken" }, { status: 409 })
        : Response.json([HOMEPAGE]),
    "/api/auth/api-keys/1": () => Response.json({ detail: "Already gone" }, { status: 404 }),
  });
  renderWithQueryClient(ApiKeysPopup, {});
  await screen.findByText("Homepage");
  await createKey();
  expect(await screen.findByText("Name taken")).toBeInTheDocument();
  await fireEvent.click(screen.getByRole("button", { name: "Revoke Homepage" }));
  await answerConfirmation(true);
  expect(await screen.findByText("Already gone")).toBeInTheDocument();
});

it("lists a key created before the others could be read", async () => {
  const outage = mockOutage({
    "/api/auth/api-keys": { ...HOMEPAGE, id: 2, name: "Script", key: "k" },
  });
  renderWithQueryClient(ApiKeysPopup, {});
  await screen.findByRole("button", { name: "Retry API keys" });
  outage.restore();
  await createKey();
  expect(await screen.findByRole("button", { name: "Revoke Script" })).toBeInTheDocument();
});

it("reads the keys again after a failure", async () => {
  const outage = mockOutage({ "/api/auth/api-keys": [HOMEPAGE] });
  renderWithQueryClient(ApiKeysPopup, {});
  await screen.findByRole("button", { name: "Retry API keys" });
  outage.restore();
  await retryEach("API keys");
  expect(await screen.findByText("Homepage")).toBeInTheDocument();
});

it.each(["Close popup", "Close"])("closes with %s", async (name) => {
  renderCard();
  uiState.openPopupByName("api-keys");
  await fireEvent.click(screen.getByRole("button", { name }));
  expect(uiState.openPopup).toBeNull();
});
