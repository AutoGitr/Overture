import { afterEach, expect, it, vi } from "vitest";
import { appUpdate } from "../lib/stores/appUpdate.svelte";
import { reloadOnStaleBuild } from "../lib/utils/staleBuild";
import { mockFetch } from "./helpers/fetch";

vi.mock("../lib/stores/appUpdate.svelte", { spy: true });
vi.mock("../lib/utils/staleBuild", { spy: true });

afterEach(() => {
  vi.resetModules();
  document.body.replaceChildren();
});

it("mounts Overture in the page, follows updates and reloads a stale build", async () => {
  vi.spyOn(appUpdate, "register").mockReturnValue();
  mockFetch({ detail: "Service unavailable" }, { status: 503 });
  const target = document.createElement("div");
  target.id = "app";
  document.body.append(target);

  const { unmount } = await import("svelte");
  const { default: app } = await import("../main");

  await vi.waitFor(() => expect(target).toHaveTextContent("Service unavailable"));
  expect(reloadOnStaleBuild).toHaveBeenCalledWith(window, expect.stringContaining("main"));
  expect(appUpdate.register).toHaveBeenCalledOnce();
  await unmount(app);
});

it("says so when the page has nowhere to mount it", async () => {
  await expect(import("../main")).rejects.toThrow("index.html has no #app element");
});
