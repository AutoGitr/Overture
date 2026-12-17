import { NamedError } from "../../helpers/errors";
import { afterEach, describe, expect, it, vi } from "vitest";
import { client } from "../../../generated/rest/client.gen";
import {
  removeCollectionTheme,
  getSettings,
  logout,
  updateBackupSchedule,
} from "../../../generated/rest/sdk.gen";
import {
  ApiError,
  overtureFetch,
  resetTransportSession,
  setUnauthorizedHandler,
} from "../../../lib/rest/transport";
import { mockFetch } from "../../helpers/fetch";

describe("REST transport", () => {
  afterEach(() => {
    client.setConfig({ baseUrl: location.origin });
    setUnauthorizedHandler(null);
    resetTransportSession();
  });

  it("sends credentials for reads", async () => {
    const { calls } = mockFetch({});

    await overtureFetch(`${location.origin}/api/settings`);

    expect(calls[0]?.init.credentials).toBe("include");
  });

  it("adds csrf to mutating requests when the cookie exists", async () => {
    document.cookie = "overture_csrf=csrf-token; path=/";
    const { calls } = mockFetch({});

    await overtureFetch(`${location.origin}/api/settings`, { method: "PUT" });

    expect(new Headers(calls[0]?.init.headers).get("X-CSRF-Token")).toBe("csrf-token");
  });

  it("omits csrf when the cookie is absent", async () => {
    const { calls } = mockFetch({});

    await overtureFetch(`${location.origin}/api/settings`, { method: "PUT" });

    expect(new Headers(calls[0]?.init.headers).has("X-CSRF-Token")).toBe(false);
  });

  it("reports session expiry for authenticated failures", async () => {
    const expired = vi.fn<() => void>();
    setUnauthorizedHandler(expired);
    mockFetch({ detail: "token expired" }, { status: 401 });

    await expect(overtureFetch(`${location.origin}/api/auth/me`)).rejects.toMatchObject({
      message: "Your session has expired. Please sign in again.",
      status: 401,
    });
    expect(expired).toHaveBeenCalledOnce();
  });

  it("keeps a failed sign-in local to the login form", async () => {
    const expired = vi.fn<() => void>();
    setUnauthorizedHandler(expired);
    mockFetch({ detail: "Invalid credentials" }, { status: 401 });
    await expect(
      overtureFetch(`${location.origin}/api/auth/login`, { method: "POST" }),
    ).rejects.toMatchObject({
      status: 401,
    });
    expect(expired).not.toHaveBeenCalled();
  });

  it("represents network failures without exposing browser diagnostics", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("token=private at https://private.test")),
    );
    await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toMatchObject({
      status: 0,
      message: "Could not reach Overture. Check your connection and try again.",
      retryable: true,
    });
  });

  it.each(["/api/settings", "/api/auth/me", "/api/auth/config"])(
    "discards a late unauthorized response after the session has changed: %s",
    async (path) => {
      const expired = vi.fn<() => void>();
      setUnauthorizedHandler(expired);
      const { promise: response, resolve: respond } = Promise.withResolvers<Response>();
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => response),
      );
      const request = overtureFetch(`${location.origin}${path}`);
      const rejected = expect(request).rejects.toMatchObject({ name: "AbortError" });
      resetTransportSession();
      respond(new Response(null, { status: 401 }));
      await rejected;
      expect(expired).not.toHaveBeenCalled();
    },
  );

  it("honors caller cancellation without converting it to a network error", async () => {
    const controller = new AbortController();
    controller.abort();
    const { fetchMock } = mockFetch({});
    await expect(
      overtureFetch(`${location.origin}/api/settings`, { signal: controller.signal }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("uses a safe fallback for non-JSON proxy failures", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("<html>private upstream</html>", { status: 502 })),
    );
    await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toMatchObject({
      message: "Overture is unavailable. Please try again.",
      status: 502,
    });
  });

  it("retries only unreachable and server errors", () => {
    expect(new ApiError("error", 500).retryable).toBe(true);
    expect(new ApiError("error", 403).retryable).toBe(false);
  });

  it("throws the server's error message", async () => {
    mockFetch({ detail: "Plex refused the request" }, { status: 502 });

    await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toThrow(
      "Plex refused the request",
    );
  });

  it("normalizes validation arrays into readable messages", async () => {
    mockFetch(
      {
        detail: [
          { loc: ["body", "cron_expression"], msg: "Invalid cron expression" },
          { loc: ["body", "retention", "latest"], msg: "Input should be greater than 0" },
        ],
      },
      { status: 422 },
    );

    await expect(updateBackupSchedule({ body: {} })).rejects.toThrow(
      "body.cron_expression: Invalid cron expression; body.retention.latest: Input should be greater than 0",
    );
  });

  it("preserves 204 responses for generated parsing", async () => {
    mockFetch({}, { status: 204 });

    await expect(logout()).resolves.toBeNull();
  });

  it("uses generated path and query encoding", async () => {
    client.setConfig({ baseUrl: location.origin });
    const { calls } = mockFetch({ status: "ok" });

    await removeCollectionTheme({
      path: { collection_id: 12 },
      query: { forget: true, delete_from_server: true },
    });

    expect(calls[0]?.url).toBe("/api/collections/12/theme?forget=true&delete_from_server=true");
  });

  it("supports generated reads through the configured transport", async () => {
    const { calls } = mockFetch({ workflow: "themes" });
    client.setConfig({ baseUrl: location.origin });

    const settings = await getSettings();

    expect(settings).toMatchObject({ workflow: "themes" });
    expect(calls[0]?.url).toBe("/api/settings");
  });

  it("leaves out validation entries it cannot read", async () => {
    mockFetch(
      {
        detail: [
          null,
          "text",
          ["list"],
          { loc: ["body"] },
          { msg: "Pick one source" },
          { loc: ["body", "items", 2, null], msg: "Too long" },
        ],
      },
      { status: 422 },
    );

    await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toThrow(
      "Pick one source; body.items.2: Too long",
    );
  });

  it.each([[{ detail: { code: 1 } }], [["unexpected"]]])(
    "names the status of a refusal whose body says nothing readable: %j",
    async (body) => {
      mockFetch(body, { status: 409 });

      await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toThrow(
        "Request failed (HTTP 409).",
      );
    },
  );

  it("passes on why a request was cancelled while it was sent", async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        controller.abort(new Error("No longer needed"));
        throw new TypeError("aborted");
      }),
    );

    await expect(
      overtureFetch(`${location.origin}/api/settings`, { signal: controller.signal }),
    ).rejects.toThrow("No longer needed");
  });

  it("keeps the browser's own cancellation apart from a lost connection", async () => {
    const cancelled = new NamedError("The page is leaving", "AbortError");
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(cancelled));

    await expect(overtureFetch(`${location.origin}/api/settings`)).rejects.toBe(cancelled);
  });
});
