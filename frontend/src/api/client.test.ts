import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, setCsrfToken } from "./client";
import { startDemo } from "./auth";

afterEach(() => { vi.unstubAllGlobals(); setCsrfToken(null); });

describe("BFF API client", () => {
  it("includes cookies and the CSRF token for mutations", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock); setCsrfToken("csrf-value");
    await api("/api/genie/conversations", { method: "POST", body: "{}" });
    const [, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(request.credentials).toBe("include");
    expect(new Headers(request.headers).get("X-Genie-CSRF")).toBe("csrf-value");
  });

  it("includes CSRF on the protected pending-order read", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock); setCsrfToken("csrf-pending");
    await api("/api/genie/pending-orders/pending-1", { csrf: true });
    const [, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(request.credentials).toBe("include");
    expect(new Headers(request.headers).get("X-Genie-CSRF")).toBe("csrf-pending");
  });

  it("uses the bootstrap header without adding a frontend token", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api("/api/genie/session/demo", { method: "POST", bootstrap: true, body: "{}" });
    const [, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(new Headers(request.headers).get("X-Genie-Request")).toBe("1");
    expect(new Headers(request.headers).has("Authorization")).toBe(false);
  });

  it("uses the demo BFF contract and keeps no token in browser storage", async () => {
    const session = { authenticated: true, user_id: "user-1", email: null, city: "Pune", diet: "veg", default_budget_paise: 50000, allergens: [], session_expires_at: "2099-01-01T00:00:00Z", csrf_token: "csrf-session" };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(session), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const result = await startDemo({ diet: "veg", allergens: [], city: "Pune", budget: 50000 });
    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/api/genie/session/demo");
    expect(JSON.parse(String(request.body))).toEqual({ diet: "veg", allergens: [], city: "Pune", budget: 50000 });
    expect(request.credentials).toBe("include");
    expect(result.csrf_token).toBe("csrf-session");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("turns expired sessions and unsafe errors into safe messages", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "expired" }), { status: 401, headers: { "Content-Type": "application/json" } })));
    await expect(api("/api/genie/session")).rejects.toMatchObject({ status: 401, message: "expired" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("traceback and database password", { status: 500 })));
    await expect(api("/api/genie/session")).rejects.toMatchObject({ status: 500, message: "Twiggy Genie is having trouble right now. Please try again shortly." });
  });

  it("maps network errors without leaking the native exception", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("sensitive transport detail")));
    await expect(api("/api/genie/session")).rejects.toBeInstanceOf(ApiError);
    await expect(api("/api/genie/session")).rejects.toMatchObject({ message: "Can't reach Twiggy Genie. Check your connection and try again." });
  });
});
