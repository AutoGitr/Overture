<script module lang="ts">
  export type ListboxItem = {
    key: string;
    label: string;
    detail?: string;
    selected: boolean;
    disabled?: boolean;
    group?: string;
  };
</script>

<script lang="ts">
  let {
    id,
    label,
    items,
    multiple = false,
    active,
    anchor,
    onchoose,
  }: {
    id: string;
    label: string;
    items: readonly ListboxItem[];
    /** Several options can be selected at once. */
    multiple?: boolean;
    active: number;
    /** The control the list opens beside. */
    anchor?: HTMLElement;
    onchoose: (index: number) => void;
  } = $props();

  $effect(() => {
    if (active >= 0) {
      document.getElementById(`${id}-${active}`)?.scrollIntoView({ block: "nearest" });
    }
  });
</script>

<!-- Keep focus on the combobox trigger while choosing an option or
     scrolling the list, which a focusable scroller would take. -->
<ul
  {id}
  class="menu-surface"
  popover="manual"
  role="listbox"
  aria-label={label}
  aria-multiselectable={multiple || undefined}
  {@attach (list) => list.showPopover({ source: anchor })}
  onpointerdown={(event) => event.preventDefault()}
>
  {#each items as item, index (item.key)}
    {#if item.group && item.group !== items[index - 1]?.group}
      <li class="caps-label group-label" role="presentation">{item.group}</li>
    {/if}
    <li
      id="{id}-{index}"
      role="option"
      aria-selected={item.selected}
      aria-disabled={item.disabled || undefined}
      class={["menu-option", { active: index === active }]}
      onclick={() => {
        if (!item.disabled) onchoose(index);
      }}
      onkeydown={(event) => {
        if ((event.key === "Enter" || event.key === " ") && !item.disabled) onchoose(index);
      }}
    >
      <span>{item.label}</span>{#if item.detail}<span class="detail">{item.detail}</span>{/if}
    </li>
  {/each}
</ul>

<style>
  /* The list opens below its control, else on whichever side holds all of it,
     and takes what room there is where neither side does. */
  ul {
    position-area: block-end span-inline-end;
    position-try-fallbacks:
      flip-block,
      flip-inline,
      flip-block flip-inline,
      --below,
      --above;
    position-visibility: anchors-visible;
    inset: auto;
    width: max-content;
    min-width: anchor-size(width);
    max-width: 100vw;
    max-height: 32rem;
    margin: 2px 0;
    overflow-x: hidden;
    overflow-y: auto;
    overscroll-behavior: contain;
    list-style: none;
  }

  @position-try --below {
    position-area: block-end span-inline-end;
    width: auto;
    min-height: 180px;
    max-height: calc(100% - 4px);
  }

  @position-try --above {
    position-area: block-start span-inline-end;
    width: auto;
    max-height: calc(100% - 4px);
  }

  .group-label {
    padding: var(--space-2) var(--space-3) var(--space-1);
  }

  .menu-option {
    justify-content: space-between;
  }

  .detail {
    flex-shrink: 0;
    color: var(--text-tertiary);
    font-weight: 400;
  }
</style>
