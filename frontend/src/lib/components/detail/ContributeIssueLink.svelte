<script lang="ts">
  import githubIcon from "../../../assets/icons/github.svg";
  import type { ContributionIssue } from "../../../generated/rest/types.gen";
  import IdBadge from "../ui/IdBadge.svelte";

  /** Opens the OvertureDB issue that contributes an entry or a preset, filled in. */
  let {
    issue,
    label = "Contribute to OvertureDB on GitHub",
  }: {
    issue: ContributionIssue | null | undefined;
    /** What the issue contributes, before its notes. */
    label?: string;
  } = $props();
</script>

{#if issue?.url}
  {const title = $derived([label, ...issue.notes].join("\n"))}
  <IdBadge
    href={issue.url}
    {title}
    icon={githubIcon}
    alt="GitHub"
    --id-badge-icon-filter="var(--mono-logo-filter)"
  />
{/if}
