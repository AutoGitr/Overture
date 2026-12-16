<script lang="ts">
  import type { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import CollectionScheduleFields from "./CollectionScheduleFields.svelte";
  import DetailForm from "../detail/DetailForm.svelte";

  let { editor }: { editor: CollectionDraft | CollectionEditor } = $props();
  let policy = $derived(editor.rule);
</script>

<DetailForm
  collapsible
  title="Active dates"
  description="When the collection is on the server each year."
  busy={editor.busy}
  disabled={editor.libraryIds.length === 0}
>
  <CollectionScheduleFields bind:policy level="collection" defaults={editor.defaults.data} />
</DetailForm>
