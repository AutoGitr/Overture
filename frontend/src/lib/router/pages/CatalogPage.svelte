<script lang="ts">
  import DetailPanel from "../../components/detail/DetailPanel.svelte";
  import { uiState } from "../../stores/uiState.svelte";

  $effect(() => {
    uiState.mobileShowDetail = false;
  });
</script>

<DetailPanel />
