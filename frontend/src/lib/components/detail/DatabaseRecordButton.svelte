<script lang="ts">
  import Database from "@lucide/svelte/icons/database";
  import { uiState } from "../../stores/uiState.svelte";
</script>

<button
  type="button"
  class="tab-item"
  onclick={() => uiState.openPopupByName("database")}
  title="Open database record"
>
  <Database size={16} />
</button>
