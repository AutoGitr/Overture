import { expect, it } from "vitest";
import { mediaServerState } from "../../../lib/stores/mediaServerState.svelte";

it("replaces one server's state and adds one it has not heard of", () => {
  const reachable = { server_id: 1, title: "Plex", state: "reachable", message: "" } as const;
  mediaServerState.storeAll([reachable]);
  mediaServerState.store({
    server_id: 2,
    title: "Jellyfin",
    state: "unreachable",
    message: "Refused",
  });
  expect(mediaServerState.down.map((status) => status.server_id)).toEqual([2]);

  mediaServerState.store({ server_id: 2, title: "Jellyfin", state: "reachable", message: "" });

  expect(mediaServerState.statuses.map((status) => status.state)).toEqual([
    "reachable",
    "reachable",
  ]);
  mediaServerState.storeAll([]);
});
