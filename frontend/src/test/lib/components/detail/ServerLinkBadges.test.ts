import { render, screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import ServerLinkBadges from "../../../../lib/components/detail/ServerLinkBadges.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { appSettings, mediaServers } from "../../../helpers/fixtures";

it("links only to servers that are still configured", () => {
  settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
  render(ServerLinkBadges, {
    links: [
      { serverId: 2, href: "https://jellyfin.test/item" },
      { serverId: 9, href: "https://gone.test/item" },
    ],
  });
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.getByRole("link", { name: "Open in Jellyfin" })).toBeInTheDocument();
});
