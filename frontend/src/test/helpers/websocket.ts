/** A WebSocket a test drives: it dispatches the events a server's socket would. */
export class FakeWebSocket extends EventTarget {
  static readonly instances: FakeWebSocket[] = [];

  readonly url: string;
  sent: string[] = [];
  closed = false;

  constructor(url: string) {
    super();
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(code = 1000): void {
    if (this.closed) return;
    this.closed = true;
    this.dispatchEvent(new CloseEvent("close", { code }));
  }

  open(): void {
    this.dispatchEvent(new Event("open"));
  }

  receive(data: unknown): void {
    this.dispatchEvent(
      new MessageEvent("message", {
        data: typeof data === "string" ? data : JSON.stringify(data),
      }),
    );
  }

  fail(): void {
    this.dispatchEvent(new Event("error"));
  }

  static reset(): void {
    FakeWebSocket.instances.length = 0;
  }
}
