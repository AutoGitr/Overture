<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from "@tanstack/svelte-query";
  import {
    applyArtSetMutation,
    applyCollectionArtSetMutation,
    getArtSetOptions,
    getCollectionArtSetOptions,
    listArtSetsOptions,
    listCollectionArtSetsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { ArtSetPiece, ArtSetSummary } from "../../../generated/rest/types.gen";
  import { ASSET_LABELS } from "../../../generated/settings";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { errorMessage } from "../../utils/errors";
  import DataStatus from "../ui/DataStatus.svelte";
  import FallbackImage from "../ui/FallbackImage.svelte";
  import ImageGrid from "../ui/ImageGrid.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import PopupShell from "../ui/PopupShell.svelte";

  let {
    owner,
    onclose,
  }: {
    /** The title or the collection whose art a Set fills. */
    owner: { kind: "item" | "collection"; id: number };
    onclose: () => void;
  } = $props();

  let forItem = $derived(owner.kind === "item");
  const itemSetsQuery = createQuery(() => ({
    ...listArtSetsOptions({ path: { item_id: owner.id } }),
    enabled: forItem,
  }));
  const collectionSetsQuery = createQuery(() => ({
    ...listCollectionArtSetsOptions({ path: { collection_id: owner.id } }),
    enabled: !forItem,
  }));
  let setsQuery = $derived(forItem ? itemSetsQuery : collectionSetsQuery);
  let sets = $derived(setsQuery.data?.sets ?? []);

  /** A Set's number repeats between those made for shows, movies and collections. */
  const keyOf = (row: ArtSetSummary) => `${row.kind}-${row.set_id}`;
  let chosenKey = $state<string | null>(null);
  // The most downloaded Set shows until another is chosen.
  let chosen = $derived(sets.find((row) => keyOf(row) === chosenKey) ?? sets[0] ?? null);

  let itemSetOptions = $derived(
    getArtSetOptions({
      path: { item_id: owner.id, kind: chosen?.kind ?? "movie", set_id: chosen?.set_id ?? 0 },
    }),
  );
  let collectionSetOptions = $derived(
    getCollectionArtSetOptions({
      path: { collection_id: owner.id, set_id: chosen?.set_id ?? 0 },
    }),
  );
  const itemSetQuery = createQuery(() => ({
    ...itemSetOptions,
    enabled: forItem && chosen !== null,
  }));
  const collectionSetQuery = createQuery(() => ({
    ...collectionSetOptions,
    enabled: !forItem && chosen !== null,
  }));
  let setQuery = $derived(forItem ? itemSetQuery : collectionSetQuery);
  let pieces = $derived(setQuery.data?.pieces ?? []);
  let groups = $derived([
    {
      title: "Posters",
      artType: "poster" as const,
      pieces: pieces.filter((piece) => piece.art_type !== "background"),
    },
    {
      title: "Backgrounds",
      artType: "background" as const,
      pieces: pieces.filter((piece) => piece.art_type === "background"),
    },
  ]);
  let left = $derived(pieces.filter((piece) => !piece.selected).length);

  const queryClient = useQueryClient();
  const applyToItem = createMutation(() => applyArtSetMutation());
  const applyToCollection = createMutation(() => applyCollectionArtSetMutation());
  let applying = $derived(applyToItem.isPending || applyToCollection.isPending);
  const feedback = createNotifier();

  /** A number of images, as a sentence names it. */
  const images = (count: number) => `${count} ${count === 1 ? "image" : "images"}`;

  async function apply({ kind, set_id }: ArtSetSummary) {
    feedback.clear();
    const { queryKey } = forItem ? itemSetOptions : collectionSetOptions;
    try {
      const { applied, errors } = forItem
        ? await applyToItem.mutateAsync({ path: { item_id: owner.id, kind, set_id } })
        : await applyToCollection.mutateAsync({ path: { collection_id: owner.id, set_id } });
      if (errors.length > 0) {
        feedback.error(`Applied ${images(applied)}. ${errors.join(" ")}`);
      } else {
        feedback.success(`Applied ${images(applied)} from the Set.`);
      }
    } catch (error) {
      feedback.error(errorMessage(error, "Could not apply the Set"));
    } finally {
      // Which images are selected; the art itself arrives as it is announced.
      await queryClient.invalidateQueries({ queryKey, exact: true });
    }
  }

  /** The slot an image fills, as its owner and kind of art name it. */
  function slotLabel(piece: ArtSetPiece) {
    return `${piece.target} ${ASSET_LABELS[piece.art_type].toLowerCase()}`;
  }
</script>

<PopupShell title="Mediux Sets" size="wide" {onclose}>
  {#snippet about()}
    <p>
      A Set is one creator's matching art. Applying it selects every image shown and downloads it as
      if you had chosen each one.
    </p>
  {/snippet}

  <DataStatus
    label="Sets"
    error={setsQuery.error}
    loading={setsQuery.isFetching}
    hasData={setsQuery.data !== undefined}
    onretry={async () => setsQuery.refetch()}
  />
  {#if setsQuery.isLoading}
    <p class="text-muted">Loading Sets...</p>
  {:else if chosen}
    <div class="sets">
      <ul class="set-list" aria-label="Sets">
        {#each sets as row (keyOf(row))}
          <li>
            <button
              type="button"
              class={["set", { active: row === chosen }]}
              aria-pressed={row === chosen}
              onclick={() => (chosenKey = keyOf(row))}
            >
              <span class="set-title">{row.title}</span>
              <span class="set-facts">
                by {row.creator}{row.language ? ` | ${row.language}` : ""} | {row.downloads.toLocaleString()}
                downloads
              </span>
            </button>
          </li>
        {/each}
      </ul>
      <div class="contents">
        <DataStatus
          label="Set"
          error={setQuery.error}
          loading={setQuery.isFetching}
          hasData={setQuery.data !== undefined}
          onretry={async () => setQuery.refetch()}
        />
        {#if setQuery.isLoading}
          <p class="text-muted">Loading images...</p>
        {:else if setQuery.data && pieces.length === 0}
          <p class="text-muted">
            Nothing in this Set fits. Your artwork settings may leave out its languages or shapes.
          </p>
        {/if}
        {#each groups as group (group.title)}
          {#if group.pieces.length > 0}
            <ImageGrid title={group.title} count={group.pieces.length} artType={group.artType}>
              {#each group.pieces as piece (`${slotLabel(piece)}-${piece.item_id}`)}
                <figure>
                  <div
                    class="piece"
                    style:aspect-ratio={piece.art.width && piece.art.height
                      ? `${piece.art.width} / ${piece.art.height}`
                      : null}
                  >
                    <FallbackImage
                      src={piece.art.preview_url}
                      fallbackSrc={piece.art.url}
                      alt={slotLabel(piece)}
                    >
                      {#snippet placeholder()}<span class="text-muted">No preview</span>{/snippet}
                    </FallbackImage>
                  </div>
                  <figcaption>
                    <span>{piece.target}</span>
                    {#if piece.selected}<span class="badge badge-success">Selected</span>{/if}
                  </figcaption>
                </figure>
              {/each}
            </ImageGrid>
          {/if}
        {/each}
      </div>
    </div>
  {:else if setsQuery.data}
    <p class="text-muted">Mediux has no Sets for this {forItem ? "title" : "collection"}.</p>
  {/if}

  {#snippet footer()}
    {#if chosen}
      <span class="popup-footer-note">
        {#if pieces.length > 0}
          {left === 0
            ? "Every image is selected."
            : `Selects ${images(left)} by ${chosen.creator}.`}
        {/if}
      </span>
      <PendingButton
        class="btn btn-primary"
        pending={applying}
        pendingLabel="Applying..."
        disabled={left === 0}
        onclick={async () => apply(chosen)}>Apply Set</PendingButton
      >
    {/if}
  {/snippet}
</PopupShell>

<style>
  .sets {
    display: grid;
    grid-template-columns: minmax(200px, 260px) minmax(0, 1fr);
    gap: var(--space-4);
    align-items: start;
  }

  /* Beside the images it stays in view while they scroll. */
  .set-list {
    position: sticky;
    top: var(--space-2);
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    max-height: 70dvh;
    overflow-y: auto;
    list-style: none;
  }

  .set {
    display: flex;
    flex-direction: column;
    gap: 2px;
    width: 100%;
    padding: var(--space-2);
    text-align: left;
    border: var(--border-subtle);
    border-radius: var(--radius-sm);
    background: var(--bg-secondary);
  }

  .set.active {
    border-color: var(--accent);
    background: var(--accent-muted);
  }

  .set-title {
    font-weight: 500;
    overflow-wrap: anywhere;
  }

  .set-facts {
    font-size: var(--text-xs);
    color: var(--text-secondary);
    overflow-wrap: anywhere;
  }

  .contents {
    --art-poster-width: 140px;

    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .piece {
    display: flex;
    align-items: center;
    justify-content: center;
    aspect-ratio: var(--art-aspect);
    overflow: hidden;
    border-radius: var(--radius-md);
    background: var(--bg-tertiary);
  }

  figcaption {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-2);
    padding-top: var(--space-1);
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  @media (max-width: 720px) {
    .sets {
      grid-template-columns: minmax(0, 1fr);
    }

    .set-list {
      position: static;
      max-height: 30dvh;
    }
  }
</style>
