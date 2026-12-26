import { parseJsonExact } from "./json";

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, message: string, code = "REQUEST_FAILED") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

export function getCsrfToken(): string | null {
  return csrfToken;
}

function safeMessage(status: number, body: unknown): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.length <= 240) return detail;
  }
  if (status === 401) return "Your session has expired. Please sign in again.";
  if (status === 403) return "This request could not be verified. Refresh the page and try again.";
  if (status === 404) return "That conversation or order is no longer available.";
  if (status >= 500) return "Twiggy Genie is having trouble right now. Please try again shortly.";
  return "We couldn't complete that request. Please check your details and try again.";
}

export async function api<T>(
  path: string,
  options: RequestInit & { bootstrap?: boolean; csrf?: boolean } = {},
): Promise<T> {
  const { bootstrap = false, csrf = false, headers: suppliedHeaders, ...init } = options;
  const headers = new Headers(suppliedHeaders);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (bootstrap) headers.set("X-Genie-Request", "1");
  else if ((csrf || (init.method && init.method.toUpperCase() !== "GET")) && csrfToken) {
    headers.set("X-Genie-CSRF", csrfToken);
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...init, headers, credentials: "include" });
  } catch {
    throw new ApiError(0, "Can't reach Twiggy Genie. Check your connection and try again.", "NETWORK_ERROR");
  }
  if (!response.ok) {
    let body: unknown;
    try {
      body = await response.json();
    } catch {
      body = undefined;
    }
    throw new ApiError(response.status, safeMessage(response.status, body));
  }
  if (response.status === 204) return undefined as T;
  return parseJsonExact<T>(await response.text());
}

export function apiUrl(path: string): string {
  return `${API_BASE}${path}`;
}
