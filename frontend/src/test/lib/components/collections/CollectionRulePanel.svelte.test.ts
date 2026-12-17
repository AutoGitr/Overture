import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LibrarySectionRead } from "../../../../generated/rest/types.gen";
import CollectionRulePanel from "../../../../lib/components/collections/CollectionRulePanel.svelte";
import type { CollectionEditor } from "../../../../lib/features/collections/collectionEditor.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  appSettings,
  collectionCapabilities,
  collectionRule,
  mediaServers,
} from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

const movies: LibrarySectionRead = {
  id: "movies",
  title: "Movies",
  media_type: "movie",
  server_id: 2,
  count: 3,
};

function editorOf(ids: string[], preview: Record<string, unknown> = {}) {
  const editor = $state({
    capabilities: { data: collectionCapabilities() },
    rule: collectionRule({
      smart: true,
      libraries: ids.map((library_id) => ({
        library_id,
        criteria: {
          mode: "all" as const,
          conditions: [{ kind: "field", field: "play_count", operator: "is", value: 1 }],
          groups: [],
        },
      })),
    } as never),
    generated: false,
    smart: true,
    busy: false,
    libraryIds: ids,
    options: { forLibrary: () => undefined },
    typeOf: () => "movie",
    fieldsFor: () => [],
    preview: {
      recommendation: null,
      pending: false,
      error: null,
      run: vi.fn(),
      resultFor: () => undefined,
      ...preview,
    },
  });
  return editor as unknown as CollectionEditor;
}

describe("CollectionRulePanel", () => {
  beforeEach(() =>
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") })),
  );

  it("marks each library with its server, naming one not listed by its ID", () => {
    renderWithQueryClient(CollectionRulePanel, {
      editor: editorOf(["movies", "gone"]),
      libraries: [movies],
    });
    const [first, second] = screen
      .getAllByRole("group")
      .filter((group) => group.classList.contains("criteria"));
    expect(first).toHaveAttribute("data-server", "jellyfin");
    expect(second).not.toHaveAttribute("data-server");
    expect(screen.getByText(/cannot be tested for .*Movies/)).toBeInTheDocument();
    expect(screen.getByText(/cannot be tested for gone/)).toBeInTheDocument();
  });

  it("suggests a regular collection for criteria only Overture can test", () => {
    renderWithQueryClient(CollectionRulePanel, {
      editor: editorOf(["movies"], {
        recommendation: { kind: "regular", reason: "Plex cannot test lists." },
      }),
      libraries: [movies],
    });
    expect(screen.getByText("A regular collection suits these criteria")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Switch to regular" })).toBeInTheDocument();
  });

  it.each([
    [1, "has", "it"],
    [2, "have", "them"],
  ])("counts what a preview matched, and the %i it has no facts of", (unread, verb, them) => {
    const result = { member_count: 9, members: ["First"], tmdb_unread: unread };
    renderWithQueryClient(CollectionRulePanel, {
      editor: editorOf(["movies"], { resultFor: () => result }),
      libraries: [movies],
    });
    expect(screen.getByText("9 members: First, ...")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent(`${verb} no TMDB facts yet`);
    expect(screen.getByRole("note")).toHaveTextContent(`cannot match ${them}.`);
  });

  it("says when nothing matched, or why the preview failed", async () => {
    const editor = editorOf(["movies"], {
      resultFor: () => ({ member_count: 0, members: [], tmdb_unread: 0 }),
      error: new Error("Plex is away"),
    });
    renderWithQueryClient(CollectionRulePanel, { editor, libraries: [movies] });
    expect(screen.getByText("0 members")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Plex is away");
    await fireEvent.click(screen.getByRole("button", { name: "Preview members" }));
    expect(editor.preview.run).toHaveBeenCalled();
  });
});
