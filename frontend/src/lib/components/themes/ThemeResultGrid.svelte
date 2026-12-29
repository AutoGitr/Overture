<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import {
    formatThemeDuration,
    youtubeEmbedUrl,
    type ThemeResult,
    type ThemeSource,
  } from "../../utils/themes/themeSearch";
  import type { Tone } from "../../utils/tone";

  const BADGES: Record<ThemeSource, { label: string; tone: Tone }> = {
    current: { label: "Currently selected", tone: "success" },
    overturedb: { label: "OvertureDB", tone: "accent" },
    themerrdb: { label: "ThemerrDB", tone: "warning" },
  };

  const isCurrent = (video: ThemeResult) => video.sources.includes("current");

  let {
    results,
    busyVideoId = null,
    disabled = false,
    selectLabel = (video) => (isCurrent(video) ? "Overwrite" : "Select"),
    onSelect,
  }: {
    results: ThemeResult[];
    busyVideoId?: string | null;
    disabled?: boolean;
    selectLabel?: (video: ThemeResult) => string;
    onSelect: (video: ThemeResult) => void;
  } = $props();
</script>

<div class="theme-results">
  {#each results as video (video.id)}
    <div class={["theme-card card", video.sources[0] && `is-${video.sources[0]}`]}>
      <div class="theme-card-preview">
        <iframe
          src={youtubeEmbedUrl(video.id)}
          title={video.title}
          frameborder="0"
          allow="accelerometer; encrypted-media; gyroscope"
          allowfullscreen
          loading="lazy"
        ></iframe>
      </div>
      <div class="theme-card-info">
        <div class="theme-card-header">
          {#if video.sources.length > 0}
            <div class="theme-card-badges">
              {#each video.sources as source (source)}
                <span class="badge" data-tone={BADGES[source].tone}>
                  {#if source === "current"}
                    <Check size={11} strokeWidth={2.5} />
                  {/if}
                  {BADGES[source].label}
                </span>
              {/each}
            </div>
          {/if}
          <span class="theme-card-title truncate">{video.title}</span>
        </div>

        <div class="theme-card-footer">
          <div class="theme-card-meta">
            {#if video.channel}
              <span class="theme-card-channel">{video.channel}</span>
            {/if}
            {#if video.duration}
              <span class="badge" data-tone="muted">
                {formatThemeDuration(video.duration)}
              </span>
            {/if}
          </div>

          <button
            type="button"
            class={["btn btn-sm", isCurrent(video) ? "btn-secondary" : "btn-primary"]}
            onclick={() => onSelect(video)}
            disabled={disabled || busyVideoId === video.id}
          >
            {#if busyVideoId === video.id}
              <LoaderCircle size={12} class="animate-spin" />
            {:else}
              {selectLabel(video)}
            {/if}
          </button>
        </div>
      </div>
    </div>
  {/each}
</div>

<style>
  .theme-results {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 480px), 1fr));
    gap: var(--space-4);
  }

  .theme-card {
    background: var(--bg-secondary);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }

  .theme-card.is-current {
    border-color: oklch(from var(--success) l c h / 0.45);
    box-shadow: 0 0 0 1px oklch(from var(--success) l c h / 0.15);
  }

  .theme-card.is-overturedb {
    border-color: color-mix(in oklch, var(--accent) 45%, var(--surface-glass-border));
  }

  .theme-card.is-themerrdb {
    border-color: oklch(from var(--warning) l c h / 0.4);
  }

  .theme-card-preview {
    aspect-ratio: 16/9;
    background: var(--bg-tertiary);
    width: 100%;
    min-height: 250px;
  }

  .theme-card-preview iframe {
    width: 100%;
    height: 100%;
    border: none;
    display: block;
  }

  .theme-card-info {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    background: var(--bg-secondary);
  }

  .theme-card-header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
  }

  .theme-card-badges {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    flex-shrink: 0;
  }

  .theme-card-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-primary);
    min-width: 0;
  }

  .theme-card-footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .theme-card-meta {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-xs);
    min-width: 0;
    flex-wrap: wrap;
  }

  .theme-card-channel {
    color: var(--text-secondary);
    font-size: var(--text-xs);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 220px;
  }

  .theme-card-footer .btn {
    flex-shrink: 0;
    align-self: center;
  }

  @media (max-width: 480px) {
    .theme-results {
      grid-template-columns: 1fr;
    }

    .theme-card-preview {
      min-height: 200px;
    }
  }
</style>
