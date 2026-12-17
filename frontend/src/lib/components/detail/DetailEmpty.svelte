<script lang="ts">
  import { uiState } from "../../stores/uiState.svelte";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";

  let {
    message,
  }: { /** Why nothing is open; else what to pick from the sidebar. */ message?: string } =
    $props();

  let listed = $derived(
    uiState.sidebarMode === "collections" ? ("collection" as const) : uiState.sidebarTab,
  );
  let Icon = $derived(MEDIA_ICONS[listed]);
</script>

<main class="detail-empty">
  <div class="empty-icon"><Icon size={64} /></div>
  <p>{message ?? `Select a ${listed} from the sidebar`}</p>
</main>

<style>
  .detail-empty {
    flex: 2;
    min-width: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-4);
    overflow: hidden;
    background: var(--bg-root);
    color: var(--text-tertiary);
  }

  .empty-icon {
    opacity: 0.2;
  }
</style>
