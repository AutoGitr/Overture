import { render, screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import ServerBadge from "../../../../lib/components/ui/ServerBadge.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { appSettings, mediaServers } from "../../../helpers/fixtures";

it("names a configured server as it is called now, another as it was", () => {
  settingsState.load(appSettings({ media_servers: mediaServers("plex") }));
  render(ServerBadge, { serverId: 1, name: "Old name" });
  render(ServerBadge, { serverId: 9, name: "Gone" });
  expect(screen.getByText("Plex")).toHaveAttribute("title", "Plex (plex)");
  expect(screen.getByText("Gone")).not.toHaveAttribute("title");
});
