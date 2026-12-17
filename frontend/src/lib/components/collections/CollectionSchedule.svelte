<script lang="ts">
  import { inPlace } from "../../utils/draft.svelte";
  import type { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import CollectionScheduleFields from "./CollectionScheduleFields.svelte";
  import DetailForm from "../detail/DetailForm.svelte";

  let { editor }: { editor: CollectionDraft | CollectionEditor } = $props();
</script>

<DetailForm
  collapsible
  title="Active dates"
  description="When the collection is on the server each year."
  busy={editor.busy}
  disabled={editor.libraryIds.length === 0}
>
  <CollectionScheduleFields
    policy={inPlace(() => editor.rule)}
    level="collection"
    defaults={editor.defaults.data}
  />
</DetailForm>
