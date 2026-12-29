import Construct from "./Construct.svelte";
import { expect } from "vitest";
import {
  type SvelteComponentOptions,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/svelte";
import type { Component } from "svelte";
import QueryHarness from "./QueryHarness.svelte";

/** Open a `Select` combobox and pick the named option. */
export async function chooseOption(control: HTMLElement, option: string | RegExp) {
  await fireEvent.click(control);
  await fireEvent.click(await screen.findByRole("option", { name: option }));
}

/**
 * Render a component inside the app's QueryClientProvider, as Root.svelte does.
 *
 * Props reach the component as accessors, as with `bind:`, so components that
 * edit a bindable draft in place see it owned by the test, as by their parents.
 */
export function renderWithQueryClient<Props extends Record<string, unknown>>(
  component: Component<Props>,
  props: Props = {} as Props,
) {
  const bound = Object.defineProperties(
    {},
    Object.fromEntries(
      Object.keys(props).map((key) => [
        key,
        {
          enumerable: true,
          get: () => props[key],
          set: (value: unknown) => Object.assign(props, { [key]: value }),
        },
      ]),
    ),
  ) as Props;
  const options = { props: bound } as SvelteComponentOptions<Component<Props>>;
  return render(component, options, { wrapper: QueryHarness });
}

/** Retry each failed read named by *labels*, and expect it to say nothing once it answers. */
export async function retryEach(...labels: string[]) {
  for (const label of labels) {
    const name = `Retry ${label}`;
    const retries = await screen.findAllByRole("button", { name });
    for (const retry of retries) {
      await waitFor(() => expect(retry).toBeEnabled());
      await fireEvent.click(retry);
    }
    await waitFor(() => expect(screen.queryByRole("button", { name })).toBeNull());
  }
}

/** Build what *make* creates while a component initialises, inside the app's query client. */
export function construct<T>(make: () => T): T {
  let made!: T;
  renderWithQueryClient(Construct<T>, { make, onmade: (value: T) => (made = value) });
  return made;
}
