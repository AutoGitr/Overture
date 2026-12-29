<script lang="ts">
  import type {
    LibrarySectionRead,
    TmdbCollectionResponse,
  } from "../../../generated/rest/types.gen";
  import { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import { configureSections, setSectionView } from "../../stores/sectionState.svelte";
  import CollectionConfigure from "./CollectionConfigure.svelte";
  import CollectionSaveBar from "./CollectionSaveBar.svelte";
  import DetailPanelBase from "../detail/DetailPanelBase.svelte";

  let {
    seed,
    groups,
    libraries,
  }: {
    /** The TMDB collection it starts from, once that loads. */
    seed: TmdbCollectionResponse | null;
    groups: string[];
    libraries: LibrarySectionRead[];
  } = $props();
  setSectionView(configureSections());

  const editor = new CollectionDraft(
    () => libraries,
    () => seed,
  );
  const formId = $props.id();
</script>

<DetailPanelBase subjectKey={null} title="New collection" posterUrl={null} showPoster={false}>
  {#snippet content()}<CollectionConfigure {editor} {groups} {formId} {libraries} />{/snippet}
  {#snippet footer()}<CollectionSaveBar {editor} {formId} />{/snippet}
</DetailPanelBase>
