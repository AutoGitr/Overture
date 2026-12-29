<script lang="ts">
  import { normalizeHexColor } from "../../utils/appearance";

  let {
    value = $bindable(),
    id,
    label,
    disabled = false,
  }: {
    /** A six-digit hex colour. */
    value: string;
    id: string;
    label: string;
    disabled?: boolean;
  } = $props();
</script>

<div class="color-picker-group">
  <input
    type="color"
    class="color-picker-swatch"
    bind:value
    aria-label="{label} picker"
    {disabled}
  />
  <input
    type="text"
    {id}
    class="color-hex-input text-input-mono"
    {value}
    onchange={(event) => {
      value = normalizeHexColor(event.currentTarget.value) ?? value;
      event.currentTarget.value = value;
    }}
    placeholder="#000000"
    maxlength={7}
    spellcheck="false"
    autocomplete="off"
    autocorrect="off"
    autocapitalize="off"
    aria-label="{label} hex value"
    {disabled}
  />
</div>

<style>
  .color-picker-group {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
  }

  .color-picker-swatch {
    padding: 0;
    width: 32px;
    height: 30px;
    border: var(--border-muted);
    border-radius: var(--radius-sm);
    background: transparent;
    cursor: pointer;
    box-sizing: border-box;
    flex-shrink: 0;
  }

  .color-picker-swatch:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .color-picker-swatch::-webkit-color-swatch-wrapper {
    padding: 2px;
  }

  .color-picker-swatch::-webkit-color-swatch {
    border: none;
    border-radius: 2px;
  }

  .color-picker-swatch::-moz-color-swatch {
    border: none;
    border-radius: 2px;
  }

  .color-hex-input {
    width: 82px;
    padding: var(--space-1) var(--space-2);
    font-family: var(--font-mono);
    font-size: var(--text-sm);
    text-align: left;
    box-sizing: border-box;
  }
</style>
