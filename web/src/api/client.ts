import { localiseData } from "../serverText";
// The single HTTP client for API contract v1.
// - relative base `/api/v1`, cookies only (`credentials: "include"`); tokens never touch JS
// - `X-Requested-With: pqp-web` on every POST (CSRF guard)
// - envelope + error-format parsing, typed errors
// - request timeout via AbortController
// - 401 → one `/auth/refresh` attempt → retry once, otherwise redirect to login
import {
  ERROR_CODES,
  STATUSES,
  TRUSTS,
  type Envelope,
  type ErrorCode,
  type Meta,
} from "./types";

export const API_BASE = "/api/v1";
export const CSRF_HEADER = "X-Requested-With";
export const CSRF_VALUE = "pqp-web";
export const DEFAULT_TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  readonly code: ErrorCode;
  readonly httpStatus: number | null;
  readonly requestId: string | null;

  constructor(
    code: ErrorCode,
    message: string,
    httpStatus: number | null,
    requestId: string | null,
  ) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.httpStatus = httpStatus;
    this.requestId = requestId;
  }
}

export type Query = Record<string, string | number | undefined | null>;

export interface RequestOptions {
  query?: Query;
  body?: unknown;
  timeoutMs?: number;
  signal?: AbortSignal;
}

type Method = "GET" | "POST";

// ---- unauthenticated handling (pluggable for tests) ----
function defaultUnauthenticated(): void {
  if (typeof window !== "undefined" && window.location.hash !== "#/login") {
    window.location.hash = "#/login";
  }
}
let onUnauthenticated: () => void = defaultUnauthenticated;
export function setUnauthenticatedHandler(handler: (() => void) | null): void {
  onUnauthenticated = handler ?? defaultUnauthenticated;
}

// Paths that must never trigger the refresh flow.
const NO_REFRESH_PATHS = new Set([
  "/auth/login",
  "/auth/refresh",
  "/auth/logout",
]);

let refreshInFlight: Promise<boolean> | null = null;

export function buildUrl(path: string, query?: Query): string {
  const params = new URLSearchParams();
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
    }
  }
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

function isStringArray(v: unknown): v is string[] {
  return Array.isArray(v) && v.every((x) => typeof x === "string");
}

/** Validates the `meta` block; throws INVALID_RESPONSE when it does not match the contract. */
export function parseMeta(raw: unknown): Meta {
  if (typeof raw !== "object" || raw === null) {
    throw new ApiError(
      "INVALID_RESPONSE",
      "Response has no meta block",
      null,
      null,
    );
  }
  const m = raw as Record<string, unknown>;
  const status = m["status"];
  const trust = m["trust"];
  if (
    typeof status !== "string" ||
    !(STATUSES as readonly string[]).includes(status)
  ) {
    throw new ApiError(
      "INVALID_RESPONSE",
      `Unknown meta.status: ${String(status)}`,
      null,
      null,
    );
  }
  if (
    typeof trust !== "string" ||
    !(TRUSTS as readonly string[]).includes(trust)
  ) {
    throw new ApiError(
      "INVALID_RESPONSE",
      `Unknown meta.trust: ${String(trust)}`,
      null,
      null,
    );
  }
  const optStr = (v: unknown): string | null =>
    typeof v === "string" ? v : null;
  return {
    status: status as Meta["status"],
    trust: trust as Meta["trust"],
    // Calibration is always UNVALIDATED in contract v1; anything else is not trusted.
    calibration: "UNVALIDATED",
    as_of: optStr(m["as_of"]),
    known_at: optStr(m["known_at"]),
    sources: isStringArray(m["sources"]) ? m["sources"] : [],
    flags: isStringArray(m["flags"]) ? m["flags"] : [],
    errors: isStringArray(m["errors"]) ? m["errors"] : [],
    request_id: optStr(m["request_id"]) ?? "",
  };
}

export function parseEnvelope<T>(raw: unknown): Envelope<T> {
  if (typeof raw !== "object" || raw === null || !("meta" in raw)) {
    throw new ApiError(
      "INVALID_RESPONSE",
      "Response is not a contract envelope",
      null,
      null,
    );
  }
  const r = raw as Record<string, unknown>;
  const meta = parseMeta(r["meta"]);
  const env: Envelope<T> = {
    meta,
    data: localiseData((r["data"] ?? null) as T | null),
  };
  const page = r["page"];
  if (typeof page === "object" && page !== null) {
    const p = page as Record<string, unknown>;
    env.page = {
      limit: typeof p["limit"] === "number" ? p["limit"] : 0,
      next_cursor:
        typeof p["next_cursor"] === "string" ? p["next_cursor"] : null,
    };
  }
  return env;
}

function codeForHttpStatus(status: number): ErrorCode {
  if (status === 400 || status === 422) return "VALIDATION_ERROR";
  if (status === 401) return "UNAUTHENTICATED";
  if (status === 403) return "FORBIDDEN";
  if (status === 404) return "NOT_FOUND";
  if (status === 429) return "RATE_LIMITED";
  if (status === 504) return "TIMEOUT";
  return "INTERNAL_ERROR";
}

/** Converts a non-2xx response into an ApiError using the contract error format. */
export async function parseError(res: Response): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  const fallback = codeForHttpStatus(res.status);
  if (typeof body === "object" && body !== null && "error" in body) {
    const e = (body as { error: unknown }).error;
    if (typeof e === "object" && e !== null) {
      const er = e as Record<string, unknown>;
      const rawCode = er["code"];
      const code: ErrorCode =
        typeof rawCode === "string" &&
        (ERROR_CODES as readonly string[]).includes(rawCode)
          ? (rawCode as ErrorCode)
          : fallback;
      const message =
        typeof er["message"] === "string"
          ? er["message"]
          : `HTTP ${res.status}`;
      const requestId =
        typeof er["request_id"] === "string" ? er["request_id"] : null;
      return new ApiError(code, message, res.status, requestId);
    }
  }
  return new ApiError(fallback, `HTTP ${res.status}`, res.status, null);
}

async function rawFetch(
  method: Method,
  path: string,
  opts: RequestOptions,
): Promise<Response> {
  const controller = new AbortController();
  const timeoutMs = opts.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const onOuterAbort = (): void => controller.abort();
  if (opts.signal) {
    if (opts.signal.aborted) controller.abort();
    else opts.signal.addEventListener("abort", onOuterAbort, { once: true });
  }
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: string | undefined;
  if (method === "POST") {
    headers[CSRF_HEADER] = CSRF_VALUE;
    if (opts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.body);
    }
  }
  try {
    const init: RequestInit = {
      method,
      headers,
      credentials: "include",
      cache: "no-store",
      signal: controller.signal,
    };
    if (body !== undefined) init.body = body;
    return await fetch(buildUrl(path, opts.query), init);
  } catch (err) {
    if (timedOut)
      throw new ApiError(
        "TIMEOUT",
        `Request timed out after ${timeoutMs} ms`,
        null,
        null,
      );
    if (controller.signal.aborted)
      throw new ApiError("NETWORK_ERROR", "Request aborted", null, null);
    throw new ApiError(
      "NETWORK_ERROR",
      err instanceof Error ? err.message : "Network error",
      null,
      null,
    );
  } finally {
    clearTimeout(timer);
    opts.signal?.removeEventListener("abort", onOuterAbort);
  }
}

/** One shared refresh attempt; concurrent 401s wait on the same promise. */
export function refreshSession(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = rawFetch("POST", "/auth/refresh", {})
      .then((res) => res.ok)
      .catch(() => false)
      .finally(() => {
        refreshInFlight = null;
      });
  }
  return refreshInFlight;
}

export async function request<T>(
  method: Method,
  path: string,
  opts: RequestOptions = {},
): Promise<Envelope<T>> {
  let res = await rawFetch(method, path, opts);
  if (res.status === 401 && !NO_REFRESH_PATHS.has(path)) {
    const refreshed = await refreshSession();
    if (refreshed) {
      res = await rawFetch(method, path, opts);
    }
    if (res.status === 401) {
      const err = await parseError(res);
      onUnauthenticated();
      throw err;
    }
  }
  if (!res.ok) throw await parseError(res);
  let json: unknown;
  try {
    json = await res.json();
  } catch {
    throw new ApiError(
      "INVALID_RESPONSE",
      "Response body is not JSON",
      res.status,
      null,
    );
  }
  return parseEnvelope<T>(json);
}

export const get = <T>(
  path: string,
  opts?: RequestOptions,
): Promise<Envelope<T>> => request<T>("GET", path, opts);
export const post = <T>(
  path: string,
  body?: unknown,
  opts?: RequestOptions,
): Promise<Envelope<T>> => request<T>("POST", path, { ...opts, body });
