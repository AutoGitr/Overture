<script lang="ts" generics="T">
  let { make, onmade }: { make: () => T; onmade: (made: T) => void } = $props();
  // Built while the component initialises, so what it creates finds the app's
  // query client, as in the component that owns it.
  // svelte-ignore state_referenced_locally
  onmade(make());
</script>
