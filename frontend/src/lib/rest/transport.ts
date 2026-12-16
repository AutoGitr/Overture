import type { CreateClientConfig } from "../../generated/rest/client.gen";
import { CSRF_COOKIE, CSRF_HEADER, MUTATING_METHODS } from "../../generated/settings";

const MUTATING = new Set<string>(MUTATING_METHODS);
let sessionController = new AbortController();
let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

export function reportUnauthorized(): void {
  unauthorizedHandler?.();
}

/** Cancel work from the previous session before any new session can use its results. */
export function resetTransportSession(): void {
  sessionController.abort();
  sessionController = new AbortController();
}

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }

  get retryable(): boolean {
    return this.status === 0 || this.status >= 500;
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

function cookieValue(name: string): string {
  const prefix = `${name}=`;
  const cookie = document.cookie
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(prefix));
  // The server sets URL-safe tokens, which need no decoding.
  return cookie ? cookie.slice(prefix.length) : "";
}

function validationDetailToMessage(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (!Array.isArray(detail)) return "";

  return detail
    .map((entry) => {
      if (!entry || typeof entry !== "object" || Array.isArray(entry)) return "";
      const record = entry as Record<string, unknown>;
      const msg = record.msg;
      if (typeof msg !== "string") return "";
      const loc = record.loc;
      const path = Array.isArray(loc)
        ? loc.filter((part) => typeof part === "string" || typeof part === "number").join(".")
        : "";
      return path ? `${path}: ${msg}` : msg;
    })
    .filter(Boolean)
    .join("; ");
}

function responseErrorMessage(payload: unknown, status: number): string {
  const fallback =
    status >= 500
      ? "Overture is unavailable. Please try again."
      : `Request failed (HTTP ${status}).`;
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return fallback;
  const detail = (payload as { detail?: unknown }).detail;
  return validationDetailToMessage(detail) || fallback;
}

/** Why the server refused a request, as an error to throw; *signal* ends reading it. */
async function refusal(
  response: Response,
  request: Request,
  signal: AbortSignal,
): Promise<ApiError> {
  if (response.status === 401) {
    if (new URL(request.url).pathname !== "/api/auth/login") reportUnauthorized();
    return new ApiError("Your session has expired. Please sign in again.", 401);
  }
  const payload: unknown = await response
    .clone()
    .json()
    .catch(() => null);
  signal.throwIfAborted();
  return new ApiError(responseErrorMessage(payload, response.status), response.status);
}

/** Send a request of this session, throwing an `ApiError` for any answer but a success. */
export async function overtureFetch(input: RequestInfo | URL, init?: RequestInit) {
  const request = new Request(input, { ...init, credentials: "include" });
  const signal = AbortSignal.any([sessionController.signal, request.signal]);
  signal.throwIfAborted();

  const csrf = MUTATING.has(request.method) && cookieValue(CSRF_COOKIE);
  if (csrf) request.headers.set(CSRF_HEADER, csrf);

  let response: Response;
  try {
    response = await fetch(request, { signal });
  } catch (error) {
    if (signal.aborted) throw signal.reason;
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw new ApiError("Could not reach Overture. Check your connection and try again.", 0);
  }
  signal.throwIfAborted();
  if (response.ok) return response;
  throw await refusal(response, request, signal);
}

export const createClientConfig: CreateClientConfig = (config) => ({
  ...config,
  baseUrl: config?.baseUrl || (typeof location === "undefined" ? "" : location.origin),
  fetch: overtureFetch,
});
