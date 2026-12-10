<script lang="ts">
  import { onMount, type Snippet } from "svelte";
  import { notificationState } from "../stores/notificationState.svelte";

  /**
   * Shows an ongoing condition (offline, a lost connection, a failed load) in
   * the notification stack for as long as this component is mounted, so mount
   * it only while the condition holds. The content keeps this component's
   * reactivity wherever the stack renders it.
   */
  let { children }: { children: Snippet } = $props();

  onMount(() => notificationState.pin(children));
</script>
