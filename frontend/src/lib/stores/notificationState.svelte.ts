import type { Snippet } from "svelte";
import { errorMessage } from "../utils/errors";

export type NoticeTone = "success" | "info" | "warning" | "error";

export type NoticeAction = {
  label: string;
  run: () => unknown;
  /** The action's work is in flight; shown as `pendingLabel` only if it lasts. */
  pending?: boolean;
  pendingLabel?: string;
};

export type ToastOptions = {
  title?: string;
  action?: NoticeAction;
};

export type Toast = {
  id: number;
  tone: NoticeTone;
  message: string;
  title?: string;
  action?: NoticeAction;
};

export type ConfirmOptions = {
  title: string;
  message: string;
  confirmLabel?: string;
  /** Destructive confirmations get a danger button and start focused on Cancel. */
  destructive?: boolean;
};

/** One way to carry out an action, picked in the confirmation dialog. */
export type ConfirmChoice<T extends string = string> = {
  value: T;
  label: string;
  description?: string;
  /** Why the choice is unavailable, shown instead of offering it. */
  unavailable?: string | null;
};

export type ChooseOptions<T extends string> = {
  choices: ConfirmChoice<T>[];
} & ConfirmOptions;

/** Choices to tick in any combination, at least one. */
export type SelectOptions<T extends string> = {
  /** Ticked when the dialog opens. */
  initial?: T[];
} & ChooseOptions<T>;

export type ConfirmRequest = {
  choices?: ConfirmChoice[];
  /** The choices combine: each is ticked or not, instead of one being picked. */
  multiple?: boolean;
  initial?: string[];
  /** Settles with the confirmed choices, `["confirm"]` without any, or `null` on cancel. */
  resolve: (chosen: string[] | null) => void;
} & ConfirmOptions;

/**
 * Every toast closes itself after the same time, so none needs closing by hand.
 * Hovering or focusing one holds it open while it is read.
 */
export const TOAST_DURATION_MS = 6000;

const MAX_TOASTS = 4;

/**
 * One toast's countdown. It lives in the store, not the component, because a
 * toast is re-rendered whenever a modal opens or closes (each modal hosts its
 * own region); a component-owned timer would restart.
 */
class ToastClock {
  private remaining = TOAST_DURATION_MS;
  private startedAt = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private stopped = false;
  private readonly expire: () => void;

  constructor(expire: () => void) {
    this.expire = expire;
    this.release();
  }

  /** Milliseconds of the countdown already used. */
  get elapsed(): number {
    const running = this.timer === undefined ? 0 : Date.now() - this.startedAt;
    return TOAST_DURATION_MS - this.remaining + running;
  }

  /** Pause while the toast is hovered or focused. */
  hold() {
    if (this.timer === undefined) return;
    clearTimeout(this.timer);
    this.timer = undefined;
    this.remaining -= Date.now() - this.startedAt;
  }

  /** Resume the countdown where it paused. */
  release() {
    if (this.stopped || this.timer !== undefined) return;
    this.startedAt = Date.now();
    this.timer = setTimeout(this.expire, this.remaining);
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.timer);
    this.timer = undefined;
  }
}

class NotificationState {
  toasts = $state<Toast[]>([]);
  /** Ongoing conditions rendered above the toasts until their owner unmounts. */
  pinned = $state<Snippet[]>([]);
  confirmRequest = $state<ConfirmRequest | null>(null);
  /**
   * Toast regions in mount order. A modal dialog makes everything outside it
   * inert, so every modal hosts its own region and only the newest one renders.
   */
  private hosts = $state<symbol[]>([]);
  private nextId = 1;
  private readonly clocks = new Map<number, ToastClock>();

  get activeHost(): symbol | undefined {
    return this.hosts.at(-1);
  }

  show(tone: NoticeTone, message: string, options: ToastOptions = {}): number {
    const toast: Toast = {
      id: this.nextId++,
      tone,
      message,
      title: options.title,
      action: options.action,
    };
    // Repeating a message restarts it instead of stacking copies.
    const kept = this.toasts.filter((item) => item.tone !== tone || item.message !== message);
    const next = [...kept, toast].slice(-MAX_TOASTS);
    const shown = new Set(next.map((item) => item.id));
    for (const [id, clock] of this.clocks) {
      if (shown.has(id)) continue;
      clock.stop();
      this.clocks.delete(id);
    }
    this.clocks.set(toast.id, new ToastClock(() => this.dismiss(toast.id)));
    this.toasts = next;
    return toast.id;
  }

  dismiss(id: number) {
    this.clocks.get(id)?.stop();
    this.clocks.delete(id);
    this.toasts = this.toasts.filter((toast) => toast.id !== id);
  }

  /** The countdown of a toast that is currently shown. */
  clock(id: number): ToastClock {
    const clock = this.clocks.get(id);
    if (!clock) throw new Error(`Toast ${id} is not shown`);
    return clock;
  }

  /**
   * Register a toast region; returns its release callback. The app root's
   * region always sits below modal regions, whatever order they mount in.
   */
  host(id: symbol, root: boolean): () => void {
    if (root) this.hosts.unshift(id);
    else this.hosts.push(id);
    return () => {
      this.hosts = this.hosts.filter((host) => host !== id);
    };
  }

  /** Pin markup to the top of the stack; returns its release callback. */
  pin(content: Snippet): () => void {
    this.pinned.push(content);
    return () => {
      this.pinned = this.pinned.filter((item) => item !== content);
    };
  }

  async confirm(
    options: ConfirmOptions | ChooseOptions<string> | (SelectOptions<string> & { multiple: true }),
  ): Promise<string[] | null> {
    this.settleConfirm(null);
    return new Promise((resolve) => {
      this.confirmRequest = { ...options, resolve };
    });
  }

  settleConfirm(chosen: string[] | null) {
    const request = this.confirmRequest;
    this.confirmRequest = null;
    request?.resolve(chosen);
  }
}

export const notificationState = new NotificationState();

type ToastFn = (message: string, options?: ToastOptions) => number;
export type Notifier = Record<NoticeTone, ToastFn> & {
  clear: () => void;
  /** Do *work*, saying why it failed, or *failure* without a reason; resolves whether it succeeded. */
  attempt: (failure: string, work: () => Promise<unknown>) => Promise<boolean>;
};

/**
 * A notification slot for one component or workflow: each new message
 * replaces the previous one, and `clear()` withdraws it when the user retries.
 */
export function createNotifier(): Notifier {
  let current: number | undefined;
  const clear = () => {
    if (current !== undefined) notificationState.dismiss(current);
    current = undefined;
  };
  const show =
    (tone: NoticeTone): ToastFn =>
    (message, options) => {
      clear();
      current = notificationState.show(tone, message, options);
      return current;
    };
  const error = show("error");
  return {
    success: show("success"),
    info: show("info"),
    warning: show("warning"),
    error,
    clear,
    attempt: async (failure, work) => {
      clear();
      try {
        await work();
        return true;
      } catch (error_) {
        error(errorMessage(error_, failure));
        return false;
      }
    },
  };
}

export const notify = {
  success: (message: string, options?: ToastOptions) =>
    notificationState.show("success", message, options),
  info: (message: string, options?: ToastOptions) =>
    notificationState.show("info", message, options),
  warning: (message: string, options?: ToastOptions) =>
    notificationState.show("warning", message, options),
  error: (message: string, options?: ToastOptions) =>
    notificationState.show("error", message, options),
};

/** Ask before an action; resolves `true` only when the user confirms. */
export async function confirmAction(options: ConfirmOptions): Promise<boolean> {
  return (await notificationState.confirm(options)) !== null;
}

async function confirmed<T extends string>(
  options: ChooseOptions<T> | (SelectOptions<T> & { multiple: true }),
): Promise<T[] | null> {
  const chosen = await notificationState.confirm(options);
  return (
    chosen && options.choices.map(({ value }) => value).filter((value) => chosen.includes(value))
  );
}

/** Ask how to carry out an action; resolves the confirmed choice, or `null` on cancel. */
export async function chooseAction<T extends string>(options: ChooseOptions<T>): Promise<T | null> {
  return (await confirmed(options))?.[0] ?? null;
}

/** Ask which parts of an action to carry out; resolves the ticked choices, or `null` on cancel. */
export async function selectActions<T extends string>(
  options: SelectOptions<T>,
): Promise<T[] | null> {
  return confirmed({ ...options, multiple: true });
}
