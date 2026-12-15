<script lang="ts">
  import type { Snippet } from "svelte";

  let {
    style,
    checked,
    disabled,
    dimmed = false,
    flagged = false,
    ontoggle,
    title,
    meta,
    status,
  }: {
    style: string;
    checked: boolean;
    disabled: boolean;
    dimmed?: boolean | null;
    flagged?: boolean | null;
    ontoggle: (range: boolean) => void;
    /** The row's first line: what was found. */
    title: Snippet;
    /** The row's second line: where, and what is known about it. */
    meta: Snippet;
    status?: Snippet;
  } = $props();
</script>

<!-- A link in a snippet opens what it names; it never ticks the row. -->
<!-- The label fills the list's slot; the gap below the row is its padding. -->
<label class="slot" {style}>
  <span class={["issue", { dimmed, flagged, actionable: !disabled }]}>
    <span class="checkbox">
      <input type="checkbox" {checked} {disabled} onclick={(event) => ontoggle(event.shiftKey)} />
    </span>
    <span class="details">
      <span class="line">{@render title()}</span>
      <span class="line">{@render meta()}</span>
    </span>
    <span class="status">{@render status?.()}</span>
  </span>
</label>

<style>
  .slot {
    display: block;
    padding-bottom: var(--space-1);
    box-sizing: border-box;
  }

  .issue {
    display: grid;
    /* The status takes the width of its word, so it never spills out. */
    grid-template-columns: 20px minmax(0, 1fr) minmax(24px, auto);
    align-items: center;
    gap: var(--space-2);
    height: 100%;
    padding: var(--space-2);
    border-radius: var(--radius-sm);
    background: var(--bg-secondary);
    font-size: var(--text-xs);
    box-sizing: border-box;
  }

  .dimmed {
    opacity: 0.5;
  }

  .flagged {
    border-left: 2px solid var(--warning);
  }

  .actionable {
    cursor: pointer;
  }

  @media (hover: hover) {
    .actionable:hover {
      background: var(--bg-tertiary);
    }
  }

  .checkbox,
  .status {
    display: flex;
    align-items: center;
  }

  .status {
    justify-content: center;
    white-space: nowrap;
  }

  .details {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  /* A line too narrow for its badges cuts them at its column's edge rather
     than run under the status. */
  .line {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
    overflow: clip;
  }

  /* The lines are the panels' snippets, so their shared parts are styled here.
     Badges keep their size; names give way only to them, and a folder takes
     whatever room the line has left. */
  .issue :global {
    .badge {
      flex: none;
    }

    .issue-name {
      flex: 0 1 auto;
      color: var(--text-secondary);
    }

    /* Badges alone can fill a narrow line, so a name there keeps up to half. */
    @media (max-width: 480px) {
      .issue-name {
        flex: none;
        max-width: 50%;
      }
    }

    a.issue-name {
      color: var(--accent);
    }

    .issue-folder {
      flex: 1 1 auto;
      color: var(--text-tertiary);
    }

    .status-ok {
      color: var(--success);
      font-weight: 700;
    }

    .status-err {
      color: var(--danger);
      font-weight: 700;
    }
  }
</style>
