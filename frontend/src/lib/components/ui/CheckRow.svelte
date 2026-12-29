<script lang="ts">
  import FieldRow from "./FieldRow.svelte";

  let {
    label,
    hint,
    checked = $bindable(),
    disabled = false,
  }: {
    label: string;
    hint?: string;
    checked: boolean;
    disabled?: boolean;
  } = $props();

  const id = $props.id();
</script>

<!-- One setting that is on or off. A long name wraps beside its box. -->
<FieldRow --field-label-flex="1 1 6rem" {label} for={id} {hint}>
  <input
    {id}
    type="checkbox"
    aria-describedby={hint ? `${id}-hint` : undefined}
    bind:checked
    {disabled}
  />
</FieldRow>
