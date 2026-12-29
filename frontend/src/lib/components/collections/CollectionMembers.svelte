<script lang="ts">
  import { settingsState } from "../../stores/settingsState.svelte";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import GripVertical from "@lucide/svelte/icons/grip-vertical";
  import X from "@lucide/svelte/icons/x";
  import DetailSection from "../detail/DetailSection.svelte";
  import FallbackImage from "../ui/FallbackImage.svelte";
  import type { LibrarySectionRead, MediaItemSummary } from "../../../generated/rest/types.gen";
  import { goToItem } from "../../router/routes";
  import { itemArtDisplayUrl } from "../../rest/artDisplay";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import type { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { librariesByServer } from "../../features/libraries.svelte";
  import ServerBadge from "../ui/ServerBadge.svelte";

  let {
    editor,
    libraryItems,
    libraries,
  }: {
    editor: CollectionEditor;
    libraryItems: MediaItemSummary[];
    libraries: LibrarySectionRead[];
  } = $props();

  let smart = $derived(editor.collection.kind === "smart");
  let itemsById = $derived(new Map(libraryItems.map((item) => [item.id, item])));
  /** The collection's members, as the library lists them, in its order. */
  let held = $derived(editor.memberIds.flatMap((id) => itemsById.get(id) ?? []));
  /** The collection's libraries, as the library list names them, in its order. */
  let collectionLibraries = $derived(
    libraries.filter((library) => editor.collection.library_ids.includes(library.id)),
  );
  // Only Plex keeps a collection's members in the order they are dragged into.
  let orderable = $derived(
    !smart &&
      collectionLibraries.some(
        (library) => settingsState.server(library.server_id)?.type === "plex",
      ),
  );
  /** The group of members held in none of the collection's libraries. */
  const OTHER_LIBRARIES = "";
  /** The first of the collection's libraries holding a member, where it is listed. */
  function libraryOf(member: MediaItemSummary): string {
    return (
      collectionLibraries.find((library) => member.library_ids.includes(library.id))?.id ??
      OTHER_LIBRARIES
    );
  }
  /**
   * Members by library, grouped by server in MEDIA_SERVERS order, then by title.
   * A title on several servers is listed once, under the first that holds it.
   */
  let memberGroups = $derived(
    [
      ...librariesByServer(collectionLibraries).flatMap((group) =>
        group.libraries.map((library) => ({
          ...library,
          server: group.label,
          serverId: group.server.id,
        })),
      ),
      { id: OTHER_LIBRARIES, title: "Other libraries", server: "", serverId: null },
    ]
      .map((library) => ({
        id: library.id,
        title: library.title,
        server: library.server,
        serverId: library.serverId,
        members: held.filter((member) => libraryOf(member) === library.id),
      }))
      .filter((group) => group.members.length > 0),
  );

  // Plex orders each library's copy of a collection on its own.
  function moveTo(member: MediaItemSummary, neighbour: MediaItemSummary) {
    void editor.moveMember(member.id, neighbour.id);
  }
  let draggedId = $state<number | null>(null);
  let search = $state("");
  let query = $derived(search.trim().toLowerCase());
  /** The titles of its libraries a search finds that are not members yet. */
  let available = $derived(
    libraryItems.filter(
      (item) =>
        item.library_ids.some((id) => editor.collection.library_ids.includes(id)) &&
        !editor.memberIds.includes(item.id) &&
        item.title.toLowerCase().includes(query),
    ),
  );
</script>

<section aria-label="Collection members">
  <DetailSection
    title="Members"
    description={smart
      ? "Plex decides the members and their order from the smart filter."
      : orderable
        ? "Add, remove or drag members into place. The next sync sends them."
        : "Add or remove members. The next sync sends them."}
  >
    <span class="badge" data-tone="muted" aria-label="Resolved member count"
      >{editor.collection.child_count} members</span
    >
    {#if editor.manualMembersAllowed}
      <label class="form-label add-member">
        Add item
        <input
          type="search"
          placeholder="Search library"
          bind:value={search}
          disabled={editor.busy}
        />
      </label>
    {/if}
    {#if editor.manualMembersAllowed && query}
      {#each available.slice(0, 20) as item (item.id)}
        <button
          type="button"
          class="btn btn-ghost"
          disabled={editor.busy}
          onclick={() => void editor.addMember(item.id)}
        >
          Add {item.title}
          {item.year ? `(${item.year})` : ""}
        </button>
      {/each}
      {#if available.length === 0}<p class="text-muted">No matching library items.</p>{/if}
    {/if}

    {#if held.length > 0}
      {#each memberGroups as group, groupIndex (group.id)}
        {#if group.server && group.serverId != null && group.server !== memberGroups[groupIndex - 1]?.server}
          <h4 class="server-heading"><ServerBadge serverId={group.serverId} /></h4>
        {/if}
        <section
          class="member-group"
          aria-label="{group.server ? `${group.server} · ` : ''}{group.title} members"
        >
          {#if memberGroups.length > 1 || editor.collection.library_ids.length > 1}
            <h4 class="form-label">{group.title}</h4>
          {/if}
          <ol class="member-list">
            {#each group.members as member, index (member.id)}
              <li
                class="member-row"
                ondragover={(event) => {
                  if (orderable) event.preventDefault();
                }}
                ondrop={(event) => {
                  if (!orderable) return;
                  event.preventDefault();
                  const dragged = group.members.find(({ id }) => id === draggedId);
                  if (dragged && dragged !== member) moveTo(dragged, member);
                  draggedId = null;
                }}
              >
                {#if orderable}
                  <button
                    type="button"
                    class="btn btn-ghost btn-icon drag-handle"
                    draggable={!editor.busy}
                    aria-label="Drag {member.title} to reorder"
                    disabled={editor.busy}
                    ondragstart={(event) => {
                      draggedId = member.id;
                      if (!event.dataTransfer) {
                        return;
                      }

                      event.dataTransfer.effectAllowed = "move";
                      event.dataTransfer.setData("text/plain", String(member.id));
                    }}
                    ondragend={() => (draggedId = null)}><GripVertical size={16} /></button
                  >
                {/if}
                <button
                  type="button"
                  class="btn btn-ghost member-title"
                  onclick={() => void goToItem(member)}
                >
                  {#snippet placeholder()}
                    {const Icon = $derived(MEDIA_ICONS[member.media_type])}
                    <Icon size={16} />
                  {/snippet}
                  <span class="member-poster"
                    ><FallbackImage
                      src={itemArtDisplayUrl(member, "poster")}
                      alt=""
                      {placeholder}
                    /></span
                  >
                  <span class="member-name">
                    {member.title}
                    {member.year ? `(${member.year})` : ""}
                  </span>
                </button>
                <div class="member-actions">
                  {#if orderable}
                    {const above = $derived(group.members[index - 1])}
                    {const below = $derived(group.members[index + 1])}
                    <button
                      type="button"
                      class="btn btn-ghost btn-icon"
                      aria-label="Move {member.title} up"
                      disabled={editor.busy || !above}
                      onclick={above && (() => moveTo(member, above))}><ArrowUp size={16} /></button
                    >
                    <button
                      type="button"
                      class="btn btn-ghost btn-icon"
                      aria-label="Move {member.title} down"
                      disabled={editor.busy || !below}
                      onclick={below && (() => moveTo(member, below))}
                      ><ArrowDown size={16} /></button
                    >
                  {/if}
                  {#if editor.manualMembersAllowed}<button
                      type="button"
                      class="btn btn-ghost btn-icon"
                      disabled={editor.busy}
                      aria-label="Remove {member.title} from collection"
                      onclick={() => void editor.removeMember(member.id)}><X size={16} /></button
                    >{/if}
                </div>
              </li>
            {/each}
          </ol>
        </section>
      {/each}
    {:else}<p class="text-muted">
        {smart
          ? "No items currently match the smart filter."
          : editor.manualMembersAllowed
            ? "No members yet. Search your library to add an item."
            : "No members yet. Sync the saved sources to populate this collection."}
      </p>{/if}
  </DetailSection>
</section>

<style>
  .server-heading {
    display: flex;
  }

  .add-member {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    min-width: 0;
  }
  .member-group {
    margin-top: var(--space-4);
  }
  .member-group h4 {
    margin: 0 0 var(--space-1);
  }
  .member-list {
    list-style: none;
  }
  .member-row {
    display: flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-2) 0;
    border-bottom: var(--border-subtle);
  }
  .member-row:last-child {
    border-bottom: 0;
  }
  .drag-handle {
    cursor: grab;
    flex-shrink: 0;
  }
  .member-poster {
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    width: 32px;
    aspect-ratio: 2 / 3;
    border-radius: var(--radius-sm);
    overflow: hidden;
    background: var(--bg-tertiary);
  }
  .member-title {
    flex: 1;
    min-width: 0;
    justify-content: flex-start;
    text-align: left;
  }
  .member-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .member-actions {
    display: flex;
    flex-shrink: 0;
  }
</style>
