/** An error as the browser raises one, told apart by its *name*. */
export class NamedError extends Error {
  override readonly name: string;

  constructor(message: string, name: string) {
    super(message);
    this.name = name;
  }
}
