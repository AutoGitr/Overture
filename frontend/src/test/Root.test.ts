import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import Root from "../Root.svelte";
import { mockFetch, mockFetchRoutes } from "./helpers/fetch";

describe("application session screen", () => {
  it("shows the connection failure rather than the login form, then retries", async () => {
    mockFetch({ detail: "Service unavailable" }, { status: 503 });
    render(Root);
    expect(await screen.findByRole("alert")).toHaveTextContent("Service unavailable");
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
    mockFetch({
      authenticated: false,
      auth_mode: "password",
      oidc_enabled: false,
      display_name: "Sign in with SSO",
      auto_login: false,
    });
    await fireEvent.click(screen.getByRole("button", { name: "Retry connection" }));
    expect(await screen.findByLabelText("Password")).toBeInTheDocument();
  });

  it("rechecks an unavailable session when the browser reconnects", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    render(Root);
    await screen.findByRole("button", { name: "Retry connection" });
    const { fetchMock } = mockFetch({
      authenticated: false,
      auth_mode: "password",
      oidc_enabled: false,
      display_name: "Sign in with SSO",
      auto_login: false,
    });
    await fireEvent(window, new Event("online"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(await screen.findByLabelText("Password")).toBeInTheDocument();
  });

  it("opens the app for a signed-in session, and leaves it on logging out", async () => {
    const config = {
      auth_mode: "password",
      oidc_enabled: false,
      display_name: "Sign in with SSO",
      auto_login: false,
    };
    const { calls } = mockFetchRoutes({
      "/api/auth/me": { authenticated: true },
      "/api/auth/config": config,
      "/api/auth/logout": { redirect_url: "/login?logged_out=1" },
    });
    render(Root);
    await fireEvent.click(await screen.findByLabelText("Open menu"));
    await fireEvent.click(screen.getByText("Logout"));
    await waitFor(() => expect(calls.some((call) => call.url === "/api/auth/logout")).toBe(true));
  });

  it("signs in from the login form", async () => {
    mockFetchRoutes({
      "/api/auth/me": { authenticated: false },
      "/api/auth/config": {
        auth_mode: "password",
        oidc_enabled: false,
        display_name: "Sign in with SSO",
        auto_login: false,
      },
      "/api/auth/login": { authenticated: true },
    });
    render(Root);
    await fireEvent.input(await screen.findByLabelText("Password"), {
      target: { value: "secret" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Sign In" }));
    expect(await screen.findByLabelText("Open menu")).toBeInTheDocument();
  });

  it("says so once the browser has been offline for a moment", async () => {
    mockFetch({ detail: "Service unavailable" }, { status: 503 });
    render(Root);
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await fireEvent(window, new Event("offline"));
    expect(await screen.findByText("You're offline")).toBeInTheDocument();
    vi.restoreAllMocks();
    await fireEvent(window, new Event("online"));
    await waitFor(() => expect(screen.queryByText("You're offline")).toBeNull());
  });
});
