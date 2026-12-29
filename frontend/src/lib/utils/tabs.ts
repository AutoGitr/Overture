/** Arrow keys, Home and End move through a row's tabs, opening each; its other buttons keep their keys. */
export function navigateTabs(event: KeyboardEvent & { currentTarget: HTMLElement }): void {
  const tabs = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button[role="tab"]')];
  const index = tabs.findIndex((tab) => tab === event.target);
  if (index === -1) return;
  const tab = {
    ArrowRight: tabs[index + 1] ?? tabs[0],
    ArrowLeft: tabs.at(index - 1),
    Home: tabs[0],
    End: tabs.at(-1),
  }[event.key];
  if (!tab) return;
  event.preventDefault();
  tab.focus();
  tab.click();
}
