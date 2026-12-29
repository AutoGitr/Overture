<script lang="ts">
  import Image from "@lucide/svelte/icons/image";
  import Music from "@lucide/svelte/icons/music";
  import type { StatusTone } from "../../utils/sidebar/sidebarShared";
  import type { CollectionView } from "../../router/routes";
  import type { Slot } from "../../utils/artTypes";
  import StatusTab from "../ui/StatusTab.svelte";
  let {
    view,
    artStatus,
    themeStatus,
    onselect,
    onclearart = null,
    oncleartheme = null,
    artBusy = false,
    themeBusy = false,
  }: {
    view: CollectionView;
    artStatus: StatusTone | null;
    themeStatus: StatusTone | null;
    onselect: (slot: Slot) => void;
    onclearart?: (() => void) | null;
    oncleartheme?: (() => void) | null;
    artBusy?: boolean;
    themeBusy?: boolean;
  } = $props();
</script>

<StatusTab
  icon={Image}
  label="Art"
  active={view !== "configure" && view !== "theme"}
  status={artStatus}
  onselect={() => onselect("poster")}
  clearLabel="Clear all art"
  onclear={onclearart}
  clearDisabled={artBusy}
/>
<StatusTab
  icon={Music}
  label="Themes"
  active={view === "theme"}
  status={themeStatus}
  onselect={() => onselect("theme")}
  clearLabel="Clear theme"
  onclear={oncleartheme}
  clearDisabled={themeBusy}
/>
