<script lang="ts">
  import { notificationState } from "../../stores/notificationState.svelte";
  import ConfirmDialog from "../ui/ConfirmDialog.svelte";
  import ToastRegion from "../ui/ToastRegion.svelte";
</script>

{#if notificationState.confirmRequest}
  <ConfirmDialog request={notificationState.confirmRequest} />
{/if}

<ToastRegion root />
