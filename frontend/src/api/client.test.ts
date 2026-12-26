import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, setCsrfToken } from "./client";
import { startDemo } from "./auth";
import { refreshCart } from "./cart";
import type { PendingOrder } from "../types/api";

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

  it("refreshes the current cart through the protected same-origin BFF", async () => {
    const current = { cart_id: "cart-1", restaurant: null, items: [], item_count: 0, total_paise: "0" };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...current, total_paise: 0 }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock); setCsrfToken("csrf-cart");
    await expect(refreshCart()).resolves.toEqual(current);
    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/api/genie/cart");
    expect(request.method).toBeUndefined();
    expect(request.credentials).toBe("include");
    expect(new Headers(request.headers).get("X-Genie-CSRF")).toBe("csrf-cart");
    expect(new Headers(request.headers).has("Authorization")).toBe(false);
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
    const result = await startDemo({ diet: "veg", allergens: [], city: "Pune", budget: "500" });
    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/api/genie/session/demo");
    expect(String(request.body)).toBe('{"diet":"veg","allergens":[],"city":"Pune","budget":500}');
    expect(request.credentials).toBe("include");
    expect(result.csrf_token).toBe("csrf-session");
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("serializes the maximum accepted rupee budget without rounding it", async () => {
    const session = { authenticated: true, user_id: "user-1", email: null, city: "Pune", diet: "veg", default_budget_paise: 0, allergens: [], session_expires_at: "2099-01-01T00:00:00Z", csrf_token: "csrf-session" };
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(session), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await startDemo({ diet: "veg", allergens: [], city: "Pune", budget: "92233720368547758" });
    const [, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(String(request.body)).toContain('"budget":92233720368547758');
  });

  it("keeps pending-order paise amounts above MAX_SAFE_INTEGER as exact strings", async () => {
    const raw = '{"id":"pending-huge","summary":{"restaurant":{"name":"Test Kitchen"},"items":[{"dish_id":"D1","name":"Feast","quantity":2,"unit_price_paise":900719925474099101,"line_total_paise":1801439850948198202}],"subtotal_paise":1801439850948198202,"total_paise":900719925474099101},"total_paise":900719925474099101,"currency":"INR","expires_at":"2099-01-01T00:00:00Z","status":"PENDING_APPROVAL","approval_required":true,"high_value_acknowledgement_required":false,"order_id":null}';
    const fetchMock = vi.fn().mockResolvedValue(new Response(raw, { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock); setCsrfToken("csrf-pending");
    const order = await api<PendingOrder>("/api/genie/pending-orders/pending-huge", { csrf: true });
    expect(order.total_paise).toBe("900719925474099101");
    expect(order.summary.total_paise).toBe("900719925474099101");
    expect(order.summary.subtotal_paise).toBe("1801439850948198202");
    expect(order.summary.items?.[0]?.unit_price_paise).toBe("900719925474099101");
    expect(order.summary.items?.[0]?.line_total_paise).toBe("1801439850948198202");
  });

  it("does not rewrite paise-like text inside JSON string values", async () => {
    const raw = '{"id":"p1","summary":{"restaurant":{"name":"\\"total_paise\\": 900719925474099101"}},"total_paise":200001,"currency":"INR","expires_at":"2099-01-01T00:00:00Z","status":"PENDING_APPROVAL","approval_required":true,"high_value_acknowledgement_required":false,"order_id":null}';
    const fetchMock = vi.fn().mockResolvedValue(new Response(raw, { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const order = await api<PendingOrder>("/api/genie/pending-orders/p1");
    expect(order.total_paise).toBe("200001");
    expect(order.summary.restaurant?.name).toBe('"total_paise": 900719925474099101');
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
