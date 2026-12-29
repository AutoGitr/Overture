<script module lang="ts">
  /** How long typed letters keep adding to one search, as a native select's do. */
  const TYPEAHEAD_RESET_MS = 500;
</script>

<script lang="ts" generics="T extends string | number | boolean | null = string">
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import type { Snippet } from "svelte";
  import type { SelectOption } from "../../utils/selectOptions";
  import Listbox, { type ListboxItem } from "./Listbox.svelte";

  let {
    value = $bindable(),
    values = $bindable(),
    options,
    id,
    label,
    title,
    placeholder = "",
    disabled = false,
    compact = false,
    accented = false,
    trigger,
    onrechoose,
  }: {
    /** The chosen option's value; one no option holds, such as `null` for none yet, shows `placeholder`. */
    value?: T | null;
    /** Bound instead of `value` to choose several: choosing an option toggles it, and the list stays open. */
    values?: readonly T[];
    options: readonly SelectOption<T>[];
    id?: string;
    /** Names the control when no external `<label for>` points to `id`. */
    label?: string;
    title?: string;
    placeholder?: string;
    disabled?: boolean;
    compact?: boolean;
    /** Highlights a `trigger` button, such as while the choice is not the default. */
    accented?: boolean;
    /** What a small button shows in place of a field with the chosen label. */
    trigger?: Snippet;
    /** Answers choosing the option already chosen, which otherwise changes nothing. */
    onrechoose?: () => void;
  } = $props();

  const listId = $props.id();
  let root: HTMLDivElement | undefined = $state();
  let button: HTMLButtonElement | undefined = $state();
  let open = $state(false);
  let active = $state(-1);
  let typed = "";
  let typedTimer: ReturnType<typeof setTimeout> | undefined;

  /** Open with no options yet, the list appears as they arrive. */
  let showing = $derived(open && options.length > 0);
  let multiple = $derived(values !== undefined);
  function isSelected(option: SelectOption<T>) {
    return values ? values.includes(option.value) : option.value === value;
  }
  let selectedIndex = $derived(options.findIndex(isSelected));
  let shown = $derived.by(() => {
    const chosen = options.filter(isSelected);
    return chosen.length > 1 ? `${chosen.length} selected` : (chosen[0]?.label ?? null);
  });
  /** Options can change while the list is open; the highlight stays within them. */
  let activeIndex = $derived(active < options.length ? active : -1);
  let items = $derived<ListboxItem[]>(
    options.map((option) => ({
      key: String(option.value),
      label: option.label,
      detail: option.detail,
      selected: isSelected(option),
      disabled: option.disabled,
      group: option.group,
    })),
  );

  /** The first enabled option from `from` on, wrapping, that `matches` accepts. */
  function nextEnabled(
    from: number,
    step: 1 | -1,
    matches: (option: SelectOption<T>) => boolean = () => true,
  ): number {
    const count = options.length;
    for (let offset = 0; offset < count; offset++) {
      const index = (((from + offset * step) % count) + count) % count;
      const option = options[index];
      if (option && !option.disabled && matches(option)) return index;
    }
    return -1;
  }

  function show(step: 1 | -1 = 1) {
    if (button?.matches(":disabled")) return;
    open = true;
    active =
      selectedIndex >= 0 && !options[selectedIndex]?.disabled
        ? selectedIndex
        : nextEnabled(step === 1 ? 0 : options.length - 1, step);
  }

  function choose(index: number) {
    const option = options[index];
    if (!option || option.disabled) return;
    if (values) {
      active = index;
      values = values.includes(option.value)
        ? values.filter((each) => each !== option.value)
        : [...values, option.value];
      return;
    }
    open = false;
    if (option.value === value) onrechoose?.();
    // A function binding may decline the value, so the shown one is re-read.
    else if (option.choose) option.choose();
    else value = option.value;
  }

  function move(step: 1 | -1) {
    if (open) active = nextEnabled(activeIndex + step, step);
    else show(step);
  }

  /** Highlights the next option whose label starts with what was just typed; false when none does. */
  function typeahead(key: string): boolean {
    clearTimeout(typedTimer);
    typedTimer = setTimeout(() => (typed = ""), TYPEAHEAD_RESET_MS);
    typed += key.toLocaleLowerCase();
    // Pressing one letter again steps through the options it starts.
    const repeated = typed === typed.charAt(0).repeat(typed.length);
    const prefix = repeated ? typed.charAt(0) : typed;
    const current = open ? activeIndex : selectedIndex;
    const from = repeated ? current + 1 : Math.max(current, 0);
    const found = nextEnabled(from, 1, (option) =>
      option.label.toLocaleLowerCase().startsWith(prefix),
    );
    if (found < 0) return false;
    if (!open) show();
    active = found;
    return true;
  }

  /** Answers a key that moves through, picks from or closes the list; false for any other. */
  function answer(key: string): boolean {
    switch (key) {
      case "ArrowDown":
      case "ArrowUp": {
        move(key === "ArrowDown" ? 1 : -1);
        return true;
      }
      case "Home":
      case "End": {
        if (!open) return false;
        active = key === "Home" ? nextEnabled(0, 1) : nextEnabled(options.length - 1, -1);
        return true;
      }
      case "Enter":
      case " ": {
        // A space continues a typed search; Enter on a closed list is the button's own.
        if (key === " " ? !!typed : !open) return false;
        if (!open) show();
        else if (activeIndex >= 0) choose(activeIndex);
        else open = false;
        return true;
      }
      case "Escape": {
        if (!open) return false;
        open = false;
        return true;
      }
    }
    return false;
  }

  function onkeydown(event: KeyboardEvent) {
    if (event.key === "Tab") {
      open = false;
    } else if (answer(event.key)) {
      event.preventDefault();
      // Escape closes the list, not the popup it sits in.
      if (event.key === "Escape") event.stopPropagation();
    } else // A key a closed list has no use for is left to the page's shortcuts.
    if (
      event.key.length === 1 &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      (typeahead(event.key) || open)
    ) {
      event.preventDefault();
    }
  }
</script>

<svelte:document
  onpointerdown={(event) => {
    if (open && event.target instanceof Node && !root?.contains(event.target)) open = false;
  }}
/>

<div class={["combobox", { compact }]} bind:this={root}>
  <button
    type="button"
    role="combobox"
    class={trigger ? ["icon-trigger", { accented }] : "trigger"}
    bind:this={button}
    {id}
    {disabled}
    {title}
    aria-label={label}
    aria-haspopup="listbox"
    aria-expanded={open}
    aria-controls={showing ? listId : undefined}
    aria-activedescendant={showing && activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
    onclick={() => (open ? (open = false) : show())}
    {onkeydown}
  >
    {#if trigger}
      {@render trigger()}
    {:else}
      <span class={["truncate", { placeholder: shown === null }]}>{shown ?? placeholder}</span>
      <ChevronDown size={14} class="chevron" />
    {/if}
  </button>
  {#if showing}
    <Listbox
      id={listId}
      label={label ? `${label} options` : "Options"}
      {items}
      {multiple}
      active={activeIndex}
      anchor={button}
      onchoose={choose}
    />
  {/if}
</div>

<style>
  .combobox {
    position: relative;
    min-width: 0;
  }

  .trigger {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
    width: 100%;
    min-height: var(--control-height);
    padding: var(--space-2) var(--space-3);
    background-color: var(--field-bg);
    border: var(--border-muted);
    border-radius: var(--radius-sm);
    box-shadow: var(--shadow-sm);
    font-size: var(--text-sm);
    color: var(--text-primary);
    text-align: left;

    @media (hover: hover) {
      &:hover:not(:disabled, :focus-visible, [aria-expanded="true"]) {
        border-color: var(--border-hover);
      }
    }

    &:focus-visible,
    &[aria-expanded="true"] {
      outline: none;
      border-color: var(--accent);
      box-shadow: var(--focus-ring);
    }

    &:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }
  }

  .compact .trigger {
    padding-block: var(--space-1);
    padding-inline: var(--space-2);
  }

  .placeholder {
    color: var(--text-tertiary);
  }

  /* A parent that sets the button into a field gives it the field's shape. */
  .icon-trigger {
    display: flex;
    align-items: center;
    gap: 3px;
    height: 100%;
    padding: var(--space-2);
    background: transparent;
    border: var(--border-subtle);
    border-width: var(--select-border-width, 1px);
    border-radius: var(--select-radius, var(--radius-sm));
    color: var(--text-tertiary);
    cursor: pointer;
    font-size: var(--text-xs);
    white-space: nowrap;

    &.accented {
      color: var(--accent);
      background: var(--accent-muted);
      border-color: var(--accent);
    }

    @media (hover: hover) {
      &:hover {
        color: var(--accent);
        background: var(--accent-muted);
        border-color: var(--accent);
      }
    }
  }

  .trigger :global(.chevron) {
    flex-shrink: 0;
    color: var(--text-tertiary);
  }
</style>
