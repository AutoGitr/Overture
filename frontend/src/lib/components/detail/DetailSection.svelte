<script lang="ts">
  import type { Snippet } from "svelte";
  import { getSectionView } from "../../stores/sectionState.svelte";
  import Disclosure from "../ui/Disclosure.svelte";

  let {
    title,
    description,
    children,
  }: {
    title: string;
    description: string;
    children: Snippet;
  } = $props();
  // The view owns the choice and decides how it starts, so a remount keeps it.
  const view = getSectionView();
  let open = $derived(view.isOpen(title));
</script>

<section class="detail-section" aria-label={title}>
  <Disclosure
    heading
    {title}
    {description}
    {open}
    ontoggle={(value) => view.setOpen(title, value)}
    --disclosure-padding="var(--section-header-padding, var(--space-3) var(--space-4))"
    --disclosure-body-padding="var(--section-padding, var(--space-4))"
    --disclosure-hover="var(--bg-hover)"
    --disclosure-radius="0"
    --disclosure-title-size="var(--text-lg)"
    --disclosure-gap="var(--space-3)"
    --disclosure-divider="var(--section-header-border, var(--border-subtle))"
  >
    {@render children()}
  </Disclosure>
</section>

<style>
  /* The accent rule along the top parts sections however they are framed; a
     border, unlike an inset shadow, stays above the header's hover fill. */
  .detail-section {
    border: var(--section-border, var(--border-subtle));
    border-top: 2px solid var(--section-accent, var(--accent));
    border-radius: var(--section-radius, var(--radius-lg));
    background: var(--section-background, var(--bg-secondary));
    overflow: hidden;
  }
</style>
