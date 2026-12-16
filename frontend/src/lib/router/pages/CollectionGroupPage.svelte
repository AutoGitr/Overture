<script lang="ts">
  import CollectionGroupManager from "../../components/collections/CollectionGroupManager.svelte";
  import DataStatus from "../../components/ui/DataStatus.svelte";
  import { allLibraries } from "../../features/libraries.svelte";
  import { routedGroup } from "../routes";

  const libraries = allLibraries();
  let group = $derived(routedGroup());
</script>

<DataStatus
  label="libraries"
  error={libraries.error}
  loading={libraries.isFetching}
  hasData={libraries.data !== undefined}
  onretry={async () => libraries.refetch()}
/>
{#if group !== null}
  <!-- Each group gets its own form, so another's edits never carry over. -->
  {#key group}<CollectionGroupManager {group} libraries={libraries.data ?? []} />{/key}
{/if}
