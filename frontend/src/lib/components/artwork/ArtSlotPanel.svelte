<script lang="ts">
  import { ASSET_LABELS, MAX_IMAGE_BYTES } from "../../../generated/settings";

  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionArtSourcesOptions,
    saveCollectionArtMutation,
    matchCollectionArtMutation,
    getTmdbArtSourcesOptions,
    matchArtMutation,
    saveArtMutation,
    saveTmdbArtMutation,
    uploadArtMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    ArtCandidate,
    ArtSetSlot,
    CatalogDraftUpdate,
    CollectionPosterStyle,
    MediaItemRead,
    SaveArtRequest,
  } from "../../../generated/rest/types.gen";
  import { invalidateSeasons, upsertLibraryItem } from "../../rest/cache";
  import { artPasteState } from "../../stores/artPasteState.svelte";
  import { artPreviewState } from "../../stores/artPreviewState.svelte";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { ArtMatch } from "../../utils/artwork/artMatch.svelte";
  import { parseArtUrl } from "../../utils/artwork/artUrls";
  import {
    beginAutoAdvance,
    catalogKey,
    collectionKey,
    handleArtworkSelectionAdvance,
  } from "../../features/autoAdvance";
  import { catalogPageRecord, handleRecordSelectionAdvance } from "../../features/recordAdvance";
  import type { RecordSlot } from "../../stores/sidebarState.svelte";
  import { errorMessage } from "../../utils/errors";
  import { present } from "../../utils/present";
  import { artSourcesOptions } from "../../features/itemPrefetch";
  import {
    openPersistedItem,
    type ArtSlotTarget,
    type CollectionArtTarget,
  } from "../../features/tmdbItems";
  import ArtMatchBar from "./ArtMatchBar.svelte";
  import ArtCard from "./ArtCard.svelte";
  import ArtSets from "./ArtSets.svelte";
  import ImageGrid from "../ui/ImageGrid.svelte";
  import { candidateImageUrl } from "../../rest/artDisplay";
  import ArtUrlEntry from "./ArtUrlEntry.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import SegmentedControl from "../ui/SegmentedControl.svelte";
  import { COLLECTION_POSTER_OPTIONS } from "../../utils/collections/collectionPosters";

  let {
    slot,
    item,
  }: {
    slot: ArtSlotTarget | CollectionArtTarget;
    /** The stored item the detail view shows. */
    item: MediaItemRead | null;
  } = $props();

  let artType = $derived(slot.artType);
  // A TMDB title has no files or server to match against; matching needs a stored item.
  let stored = $derived(
    slot.kind === "item"
      ? { id: slot.itemId, seasonId: slot.seasonId }
      : slot.kind === "collection" && slot.tmdbId !== null
        ? { id: slot.collectionId, seasonId: null }
        : null,
  );
  let tmdbTarget = $derived(
    slot.kind === "catalog"
      ? slot.catalog.entry
      : slot.kind === "tmdb"
        ? { media_type: slot.mediaType, tmdb_id: slot.tmdbId }
        : null,
  );

  // The settings can leave the media servers' art out; asking them anyway
  // serves a title TMDB offers too little for, without changing the setting.
  let askMediaServers = $state(false);
  const itemSourcesQuery = createQuery(() => ({
    ...artSourcesOptions(
      slot.kind === "item" ? slot.itemId : 0,
      artType,
      slot.kind === "item" ? slot.seasonId : null,
      askMediaServers,
    ),
    enabled: slot.kind === "item",
    // What the other sources offer stays shown while the servers are asked.
    placeholderData: (shown) => shown,
  }));
  const tmdbSourcesQuery = createQuery(() => ({
    ...getTmdbArtSourcesOptions({
      path: {
        media_type: tmdbTarget?.media_type ?? "movie",
        tmdb_id: tmdbTarget?.tmdb_id ?? 0,
        art_type: artType,
      },
      query: {
        season_num: slot.kind === "tmdb" || slot.kind === "catalog" ? slot.seasonNum : null,
      },
    }),
    enabled:
      slot.kind === "tmdb" ||
      // A title is read from TMDB first; a collection is known by its ID alone.
      (slot.kind === "catalog" &&
        !!tmdbTarget?.tmdb_id &&
        (settingsState.current.tmdb_configured || tmdbTarget.media_type === "collection")),
  }));
  const collectionSourcesQuery = createQuery(() => ({
    ...getCollectionArtSourcesOptions({
      path: {
        collection_id: slot.kind === "collection" ? slot.collectionId : 0,
        art_type: artType,
      },
    }),
    // Without a TMDB collection there may still be a listed person's art, and
    // there is always art to generate from the title.
    enabled: slot.kind === "collection",
  }));
  let sourcesQuery = $derived(
    slot.kind === "collection"
      ? collectionSourcesQuery
      : slot.kind === "item"
        ? itemSourcesQuery
        : tmdbSourcesQuery,
  );
  let sources = $derived.by((): Record<string, ArtCandidate[]> | null => {
    const available = sourcesQuery.data?.sources;
    if (slot.kind !== "catalog") return available ?? null;
    const entry = slot.catalog.detail.entry;
    const url =
      artType === "season_poster"
        ? entry.seasons?.find((season) => season.season_num === slot.seasonNum)?.poster_url
        : artType === "background"
          ? entry.background_url
          : entry[slot.catalog.posterField];
    const original: ArtCandidate[] =
      url && slot.catalog.detail.draft
        ? [
            {
              url,
              art_type: artType,
              source: "overturedb",
              width: null,
              height: null,
              hamming: null,
              iso_639_1: null,
              perfect_match: null,
              poster_style: null,
              preview_url: null,
              title: null,
              creator: null,
              generated: null,
              title_only: false,
              in_set: false,
            },
          ]
        : [];
    return { tmdb: available?.tmdb ?? [], mediux: available?.mediux ?? [], overturedb: original };
  });
  /** Media servers, and the members of a collection, whose sections are named after them. */
  let serverKeys = $derived(
    Object.keys(sources ?? {}).filter(
      (key) => !["tmdb", "mediux", "overturedb", "generated"].includes(key),
    ),
  );
  // A collection's poster link is contributed to OvertureDB as the style
  // chosen here, starting from the first its OvertureDB posters setting takes.
  let posterStyle = $derived(
    slot.kind === "collection" && slot.artType === "poster" ? slot.contributedStyle : null,
  );

  /**
   * Whose art Mediux Sets can fill, and the slot open here as a Set names it:
   * only what Overture holds, while Mediux is on.
   */
  let setTarget = $derived.by(
    (): { owner: { kind: "item" | "collection"; id: number }; slot: ArtSetSlot } | null => {
      if (!settingsState.current.mediux_art) return null;
      const base = { art_type: artType, tmdb_id: null };
      if (slot.kind === "item") {
        return {
          owner: { kind: slot.kind, id: slot.itemId },
          slot: { ...base, item_id: slot.itemId, season_id: slot.seasonId, collection_id: null },
        };
      }
      if (slot.kind === "collection") {
        return {
          owner: { kind: slot.kind, id: slot.collectionId },
          slot: { ...base, item_id: null, season_id: null, collection_id: slot.collectionId },
        };
      }
      return null;
    },
  );
  // A Set shows its own images; a title's few others are listed after them.
  let looseArt = $derived(sources?.mediux?.filter((art) => !art.in_set) ?? []);

  // Typed/pasted URL entry, shown when the clipboard cannot be read directly.
  let manualEntry = $state(false);

  let saving = $state(false);
  const uploadRequest = createMutation(() => uploadArtMutation());
  const matchArtRequest = createMutation(() => matchArtMutation());
  const saveArtRequest = createMutation(() => saveArtMutation());
  const saveTmdbArtRequest = createMutation(() => saveTmdbArtMutation());
  const saveCollectionRequest = createMutation(() => saveCollectionArtMutation());
  const matchCollectionRequest = createMutation(() => matchCollectionArtMutation());
  const match = new ArtMatch(async (args) =>
    slot.kind === "collection"
      ? matchCollectionRequest.mutateAsync({
          path: { collection_id: slot.collectionId, art_type: artType },
          query: { threshold: args.query.threshold },
        })
      : matchArtRequest.mutateAsync(args),
  );

  let runMatch = $derived(stored && (() => void match.run(stored.id, artType, stored.seasonId)));

  let autoMatch = $derived(settingsState.current.auto_match_art ? runMatch : null);
  // An automatic match shows as running from the start, rather than first
  // asking for a match it is about to run itself.
  let matchPending = $derived(
    match.loading || (!!autoMatch && !match.ran && !sourcesQuery.isError),
  );
  // The slot's sources arrive from outside the component; matching starts once they have.
  let autoMatched = false;
  $effect(() => {
    if (!autoMatch || !sourcesQuery.data || autoMatched) return;
    autoMatched = true;
    autoMatch();
  });

  const feedback = createNotifier();

  /** Sources whose own heading says where each image is from. */
  const TITLED_BY_SOURCE: ReadonlySet<string> = new Set(["tmdb", "mediux"]);

  /**
   * Save a choice. A candidate from the grid passes the image the grid shows,
   * which the detail page then shows until the server has fetched the file,
   * and the style OvertureDB holds it as, which a collection poster keeps.
   */
  async function saveArt(
    body: SaveArtRequest,
    previewUrl: string | null = null,
    heldStyle: CollectionPosterStyle | null = null,
  ) {
    if (saving) return false;
    saving = true;
    feedback.clear();
    try {
      switch (slot.kind) {
        case "collection": {
          return await saveCollectionArt(slot, body, heldStyle);
        }
        case "catalog": {
          return await saveCatalogArt(slot, body);
        }
        case "tmdb": {
          return await saveTmdbArt(slot, body);
        }
        case "item": {
          return await saveItemArt(slot, body, previewUrl);
        }
      }
    } finally {
      saving = false;
    }
  }

  async function saveCandidate(art: ArtCandidate) {
    return saveArt(
      // A generated candidate is generated again on saving, from the current title.
      art.generated
        ? { generated: art.generated, title_only: art.title_only }
        : { url: art.url, width: art.width, height: art.height },
      candidateImageUrl(art),
      art.poster_style,
    );
  }

  async function saveCollectionArt(
    target: CollectionArtTarget,
    body: SaveArtRequest,
    heldStyle: CollectionPosterStyle | null,
  ) {
    const advanceContext = beginAutoAdvance();
    try {
      await saveCollectionRequest.mutateAsync({
        body: posterStyle && body.url ? { ...body, poster_style: heldStyle ?? posterStyle } : body,
        path: { collection_id: target.collectionId, art_type: target.artType },
      });
      feedback.success(`Saved the ${ASSET_LABELS[artType].toLowerCase()}.`);
      handleRecordSelectionAdvance(
        collectionKey(target.collectionId),
        target.artType,
        advanceContext,
      );
      return true;
    } catch (error) {
      feedback.error(errorMessage(error, "Save failed"));
      return false;
    }
  }

  /** The draft change that holds *url* as the catalog entry's art of this slot. */
  function catalogChange(
    target: Extract<ArtSlotTarget, { kind: "catalog" }>,
    url: string,
  ): [CatalogDraftUpdate, RecordSlot] {
    const { artType: changed, catalog, seasonNum } = target;
    if (changed === "background") return [{ background_url: url }, "background"];
    if (seasonNum === null) return [{ [catalog.posterField]: url }, "poster"];
    const seasons = [
      ...(catalog.entry.seasons ?? []).filter((season) => season.season_num !== seasonNum),
      { season_num: seasonNum, poster_url: url },
    ].toSorted((a, b) => a.season_num - b.season_num);
    return [{ seasons }, `season:${seasonNum}`];
  }

  async function saveCatalogArt(
    target: Extract<ArtSlotTarget, { kind: "catalog" }>,
    body: SaveArtRequest,
  ) {
    // OvertureDB stores public links only, so it offers no upload.
    const [update, current] = catalogChange(target, present(body.url, "The artwork's link"));
    const advanceContext = beginAutoAdvance();
    const saved = await target.catalog.draft.save(update);
    if (saved) {
      handleRecordSelectionAdvance(
        catalogKey(target.catalog.target),
        current,
        advanceContext,
        catalogPageRecord(target.catalog),
      );
    }
    return saved;
  }

  async function saveTmdbArt(
    target: Extract<ArtSlotTarget, { kind: "tmdb" }>,
    body: SaveArtRequest,
  ) {
    const advanceContext = beginAutoAdvance();
    // The first selection stores the title; the view then follows the item.
    try {
      const result = await saveTmdbArtRequest.mutateAsync({
        body,
        path: { media_type: target.mediaType, tmdb_id: target.tmdbId, art_type: artType },
        query: { season_num: target.seasonNum },
      });
      await openPersistedItem(
        result.item,
        { artType, seasonNum: target.seasonNum },
        advanceContext,
      );
      feedback.success(`Saved the ${ASSET_LABELS[artType].toLowerCase()} and stored the title.`);
      return true;
    } catch (error) {
      feedback.error(errorMessage(error, "Save failed"));
      return false;
    }
  }

  async function saveItemArt(
    slotTarget: Extract<ArtSlotTarget, { kind: "item" }>,
    body: SaveArtRequest,
    previewUrl: string | null,
  ) {
    const target = { mediaItemId: slotTarget.itemId, artType, seasonId: slotTarget.seasonId };
    const advanceContext = beginAutoAdvance();
    // A preview stands in for what the detail page shows.
    const shownItem = item;
    const detailArtType = artType === "poster" || artType === "background" ? artType : null;
    try {
      const result = await saveArtRequest.mutateAsync({
        body,
        path: { item_id: target.mediaItemId, art_type: artType },
        query: { season_id: target.seasonId },
      });
      // Only once the server has accepted the choice.
      if (previewUrl && detailArtType && shownItem?.id === target.mediaItemId) {
        artPreviewState.show(shownItem, detailArtType, previewUrl, result.selection.job_id ?? null);
      }
      // An item without a local folder records the choice and downloads nothing.
      if (result.selection.job_id) {
        downloadState.trackQueuedItemJob({
          jobId: result.selection.job_id,
          jobType: "art",
          ...target,
        });
      }
      upsertLibraryItem(result.item);
      // Nothing to download: the item already shows its choice.
      if (!result.selection.job_id) {
        if (detailArtType) artPreviewState.clear(target.mediaItemId, detailArtType);
        feedback.success(
          `Saved the ${ASSET_LABELS[artType].toLowerCase()}; the title has no folder to download it into.`,
        );
      }
      if (target.artType === "season_poster") await invalidateSeasons(target.mediaItemId);
      await handleArtworkSelectionAdvance({
        item: result.item,
        artType: target.artType,
        seasonId: target.seasonId,
        context: advanceContext,
      });
      return true;
    } catch (error) {
      feedback.error(errorMessage(error, "Save failed"));
      return false;
    }
  }

  async function saveUrlText(text: string) {
    const url = parseArtUrl(text);
    if (!url) {
      feedback.warning("That is not an image URL");
      return false;
    }
    return saveArt({ url });
  }

  async function uploadFile(file: File) {
    if (saving) return;
    feedback.clear();
    if (file.size > MAX_IMAGE_BYTES) {
      feedback.error(`Images may be at most ${MAX_IMAGE_BYTES / 1024 / 1024} MB`);
      return;
    }
    saving = true;
    let uploaded;
    try {
      uploaded = await uploadRequest.mutateAsync({ body: file });
    } catch (error) {
      feedback.error(errorMessage(error, "Upload failed"));
      return;
    } finally {
      saving = false;
    }
    await saveArt(uploaded);
  }

  async function saveCustomUrl(text: string) {
    if (await saveUrlText(text)) manualEntry = false;
  }

  // navigator.clipboard only exists in secure contexts (HTTPS or localhost),
  // and reading can be refused; both fall back to a paste-able input.
  async function pasteFromClipboard() {
    let text: string;
    try {
      text = await navigator.clipboard.readText();
    } catch {
      manualEntry = true;
      return;
    }
    await saveUrlText(text);
  }

  // The header's paste and upload buttons save into whichever slot is shown.
  // The panel publishes what they need as values, from an effect that runs
  // only while it is shown, so nothing outside it ever reads its props.
  let uploadable = $derived(slot.kind !== "catalog");
  $effect(() => {
    artPasteState.target = {
      label: ASSET_LABELS[artType].toLowerCase(),
      // A catalog entry's draft takes one change at a time.
      busy: saving || (slot.kind === "catalog" && slot.catalog.draft.busy),
      paste: pasteFromClipboard,
      upload: uploadable ? uploadFile : null,
    };
    return () => {
      artPasteState.target = null;
    };
  });

  /** Whether a paste or drop on *target* belongs to a field or dialog. */
  function forField(target: EventTarget | null) {
    return (
      target instanceof Element && !!target.closest("input, textarea, [contenteditable], dialog")
    );
  }

  /**
   * Save the JPEG or PNG image *data* carries, or else the image URL it holds.
   *
   * @returns Whether it carried either.
   */
  function saveTransfer(data: DataTransfer) {
    const image = [...data.files].find((file) => ["image/jpeg", "image/png"].includes(file.type));
    if (image && uploadable) {
      void uploadFile(image);
      return true;
    }
    // A dragged link or image names its address in the URI list, whose lines
    // starting with # are comments.
    const link = data
      .getData("text/uri-list")
      .split(/\r?\n/)
      .find((line) => line && !line.startsWith("#"));
    const url = parseArtUrl(link ?? data.getData("text"));
    if (!url) return false;
    void saveArt({ url });
    return true;
  }

  // Ctrl/Cmd+V anywhere on the art tab saves a pasted image or URL, which also
  // works over plain HTTP where the clipboard API is unavailable.
  function handleDocumentPaste(event: ClipboardEvent) {
    const pasted = event.clipboardData;
    if (!pasted || saving || manualEntry || forField(event.target)) return;
    if (saveTransfer(pasted)) event.preventDefault();
  }

  /** A drag started on the page itself, such as of a candidate's thumbnail, which is no choice. */
  let draggingOwn = false;

  /** What a drag brings in, when the art tab can save it. */
  function draggedArt({ dataTransfer: data, target }: DragEvent): DataTransfer | null {
    if (!data || draggingOwn || forField(target)) return null;
    return data.types.includes("Files") || data.types.includes("text/uri-list") ? data : null;
  }

  // An image file or link dropped anywhere on the art tab is saved as a paste is.
  function handleDocumentDragOver(event: DragEvent) {
    const dragged = draggedArt(event);
    if (!dragged) return;
    event.preventDefault();
    dragged.dropEffect = saving ? "none" : "copy";
  }

  function handleDocumentDrop(event: DragEvent) {
    const dropped = draggedArt(event);
    if (!dropped) return;
    // The browser would otherwise open a dropped file in place of the app.
    event.preventDefault();
    if (saving || manualEntry) return;
    if (!saveTransfer(dropped)) {
      feedback.warning(
        uploadable ? "Drop a JPEG or PNG image, or a link to one" : "Drop a link to an image",
      );
    }
  }
</script>

<svelte:document
  onpaste={handleDocumentPaste}
  ondragover={handleDocumentDragOver}
  ondrop={handleDocumentDrop}
  ondragstart={() => (draggingOwn = true)}
  ondragend={() => (draggingOwn = false)}
/>

<div class="art-slot">
  <ArtMatchBar {match} {artType} {saving} pending={matchPending} onmatch={runMatch}>
    {#snippet entry()}
      {#if manualEntry}
        <ArtUrlEntry
          {saving}
          onsave={(text) => void saveCustomUrl(text)}
          oncancel={() => (manualEntry = false)}
        />
      {/if}
    {/snippet}
  </ArtMatchBar>

  {#if match.results && match.results.length > 0}
    {@render source("MATCHED", match.results, true, true)}
  {/if}

  <DataStatus
    label="art sources"
    error={sourcesQuery.error}
    loading={sourcesQuery.isFetching}
    hasData={sourcesQuery.data !== undefined}
    onretry={async () => sourcesQuery.refetch()}
  />
  {#if posterStyle}
    <div class="poster-style">
      <span class="form-label">Contribute to OvertureDB as</span>
      <SegmentedControl
        label="Contribute to OvertureDB as"
        options={COLLECTION_POSTER_OPTIONS}
        bind:value={posterStyle}
        --segmented-width="auto"
        --segmented-margin="0"
      />
      <span class="text-muted">Posters marked with a style keep it.</span>
    </div>
  {/if}
  {#if slot.kind === "collection" && slot.tmdbId === null}
    <p class="text-muted">
      Set a TMDB collection ID to browse its artwork too, or paste custom artwork.
    </p>
  {/if}
  <!-- A query that cannot run, such as TMDB's without a key, has nothing to wait for. -->
  {#if sources && !sourcesQuery.isLoading && !sourcesQuery.isError && Object.values(sources).every((arts) => arts.length === 0)}
    <p class="text-muted">No art sources found.</p>
  {/if}
  {@render listed(["tmdb", ...serverKeys])}
  {#if itemSourcesQuery.data?.media_servers_left_out}
    <button
      type="button"
      class="btn btn-secondary btn-sm slot-action"
      disabled={askMediaServers}
      onclick={() => (askMediaServers = true)}>Load from media servers</button
    >
  {/if}
  {#if setTarget}
    <ArtSets owner={setTarget.owner} open={{ slot: setTarget.slot, save: saveCandidate }} />
    {#if looseArt.length > 0}
      {@render source("Mediux, in no Set", looseArt)}
    {/if}
  {:else}
    {@render listed(["mediux"])}
  {/if}
  {@render listed(["overturedb", "generated"])}
</div>

{#snippet listed(keys: string[])}
  {#each keys as key (key)}
    {const arts = $derived(sources?.[key] ?? [])}
    {#if arts.length > 0}
      {@render source(key.toUpperCase(), arts, false, !TITLED_BY_SOURCE.has(key))}
    {/if}
  {/each}
{/snippet}

{#snippet source(title: string, arts: ArtCandidate[], matched = false, showSource = false)}
  <ImageGrid {title} count={arts.length} {matched} {artType}>
    {#each arts as art (art.url)}
      <ArtCard {art} disabled={saving} {showSource} onSelect={async () => saveCandidate(art)} />
    {/each}
  </ImageGrid>
{/snippet}

<style>
  .art-slot {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .slot-action {
    align-self: flex-start;
  }

  .poster-style {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) var(--space-3);
  }
</style>
