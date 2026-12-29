import { vi } from "vitest";

export type FetchCall = {
  url: string;
  init: RequestInit;
};

async function fetchCall(input: RequestInfo | URL, init: RequestInit = {}): Promise<FetchCall> {
  const request =
    input instanceof Request ? input : new Request(new URL(String(input), location.origin), init);
  const url = new URL(request.url, location.origin);
  return {
    url: `${url.pathname}${url.search}`,
    init: {
      ...init,
      body: init.body ?? (request.body ? await request.clone().text() : undefined),
      headers: Object.fromEntries(new Headers(init.headers ?? request.headers).entries()),
      method: init.method ?? request.method,
      credentials: init.credentials ?? request.credentials,
    },
  };
}

type Respond = (call: FetchCall) => Response | Promise<Response>;

/** Answer every request with *respond*, keeping the calls. */
function fake(respond: Respond): { calls: FetchCall[]; fetchMock: ReturnType<typeof vi.fn> } {
  const calls: FetchCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, requestInit?: RequestInit) => {
    const call = await fetchCall(input, requestInit);
    calls.push(call);
    return respond(call);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

/** A JSON answer, or an empty one for a status that takes no body. */
function answer(body: unknown, init: ResponseInit = {}): Response {
  return init.status === 204 ? new Response(null, init) : Response.json(body, init);
}

/** Answer every request alike. */
export function mockFetch(body: unknown, init?: ResponseInit) {
  return fake(() => answer(body, init));
}

/** Answer each request with the next of *responses*, and any after them with a failure. */
export function mockFetchSequence(responses: { body: unknown; init?: ResponseInit }[]) {
  return fake(() => {
    const next = responses.shift() ?? { body: {}, init: { status: 500 } };
    return answer(next.body, next.init);
  });
}

/**
 * Answer each request by its path, without the query: a value is the JSON
 * body of a 200 response, a function builds the whole response. Any other
 * path answers 404.
 */
export function mockFetchRoutes(routes: Record<string, unknown>) {
  return fake(async (call) => {
    const route = routes[new URL(call.url, location.origin).pathname];
    if (route === undefined) return Response.json({ detail: "Not Found" }, { status: 404 });
    return typeof route === "function" ? (route as Respond)(call) : Response.json(route);
  });
}

/** The JSON body of the last request sent with a method, or to a path ending in *match*. */
export function sent(calls: FetchCall[], match: string) {
  const call = calls.findLast(
    ({ init, url }) =>
      init.body !== undefined &&
      (init.method === match || new URL(url, location.origin).pathname.endsWith(match)),
  );
  return call && JSON.parse(String(call.init.body));
}

/** Refuse every request to *routes* until `restore`, which answers them as `mockFetchRoutes` does. */
export function mockOutage(routes: Record<string, unknown>) {
  let down = true;
  const answers = Object.fromEntries(
    Object.entries(routes).map(([path, route]) => [
      path,
      async (call: FetchCall) => {
        if (down) return Response.json({ detail: "Unavailable" }, { status: 400 });
        return typeof route === "function" ? (route as Respond)(call) : Response.json(route);
      },
    ]),
  );
  return {
    ...mockFetchRoutes(answers),
    restore() {
      down = false;
    },
  };
}

/** A route that answers only once `answer` is called, so a test can look at the request under way. */
export function heldRoute() {
  const { promise, resolve } = Promise.withResolvers<Response>();
  return {
    route: async () => promise,
    answer(body: unknown, { status }: { status?: number } = {}) {
      resolve(Response.json(body, { status }));
    },
  };
}
