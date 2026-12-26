import { describe, expect, it, vi } from "vitest";
import { acceptEventOnce, createSseParser, ProviderReadinessError, streamTurn } from "./streaming";
import { setCsrfToken } from "./client";
import type { GenieEvent } from "../types/api";

describe("POST SSE parser", () => {
  it("parses multiple events split across chunks, multiline data and ids", () => {
    const received: Array<{ id?: string; event: string; data: unknown }> = [];
    const parser = createSseParser((event) => received.push(event));
    parser.feed(": heartbeat\r\nid: c:4\r\nevent: assistant_delta\r\ndata: {\"conversation_id\":\"c\",\r\ndata: \"turn_id\":\"t\",\"sequence\":4,\"payload\":{\"delta\":\r\n");
    parser.feed("data: \"Hi\"}}\r\n\r\nid: c:5\nevent: assistant_completed\ndata: {\"conversation_id\":\"c\",\"turn_id\":\"t\",\"sequence\":5,\"payload\":{\"status\":\"completed\"}}\n\n");
    expect(received).toHaveLength(2);
    expect(received[0]).toMatchObject({ id: "c:4", event: "assistant_delta", data: { sequence: 4 } });
    expect(received[1]).toMatchObject({ id: "c:5", event: "assistant_completed", data: { sequence: 5 } });
  });

  it("preserves order_preview paise amounts above MAX_SAFE_INTEGER as exact strings", () => {
    const received: GenieEvent[] = [];
    const parser = createSseParser((event) => received.push(event));
    parser.feed(
      'event: order_preview\ndata: {"conversation_id":"c","turn_id":"t","sequence":2,"payload":{"preview":{"pending_order_id":"p1","total_paise":900719925474099101,"line_total_paise":123456789,"items":[{"line_total_paise":900719925474099101}]}}}\n\n',
      true,
    );
    expect(received).toHaveLength(1);
    const preview = received[0]?.data.payload.preview as { total_paise: unknown; line_total_paise: unknown; items: Array<{ line_total_paise: unknown }> };
    expect(preview.total_paise).toBe("900719925474099101");
    expect(preview.line_total_paise).toBe("123456789");
    expect(preview.items[0]?.line_total_paise).toBe("900719925474099101");
  });

  it("ignores malformed payloads and dispatches a final unterminated event", () => {
    const received: unknown[] = [];
    const parser = createSseParser((event) => received.push(event));
    parser.feed("event: error\ndata: not-json\n\n");
    parser.feed("id: c:8\nevent: assistant_completed\ndata: {\"conversation_id\":\"c\",\"turn_id\":\"t\",\"sequence\":8,\"payload\":{}}", true);
    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({ id: "c:8", event: "assistant_completed" });
  });
});

describe("streamTurn", () => {
  it("deduplicates replayed event ids and falls back to conversation sequence", () => {
    const seen = new Set<string>();
    const event = { id: "c:8", event: "tool_call_completed", data: { conversation_id: "c", turn_id: "t", sequence: 8, payload: {} } };
    expect(acceptEventOnce(event, seen)).toBe(true);
    expect(acceptEventOnce(event, seen)).toBe(false);
    expect(acceptEventOnce({ ...event, id: undefined }, seen)).toBe(false);
  });

  it("sends cookie credentials, CSRF, idempotency and replay headers on POST", async () => {
    setCsrfToken("csrf-test");
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      'id: c:1\nevent: assistant_completed\ndata: {"conversation_id":"c","turn_id":"t","sequence":1,"payload":{"status":"completed"}}\n\n',
      { headers: { "Content-Type": "text/event-stream" } },
    ));
    vi.stubGlobal("fetch", fetchMock);
    const onEvent = vi.fn();
    const lastId = await streamTurn({ conversationId: "c", message: "find dinner", idempotencyKey: "same-key", afterEventId: "c:0", onEvent });
    const [url, request] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = new Headers(request.headers);
    expect(url).toContain("/api/genie/conversations/c/messages/stream");
    expect(request.method).toBe("POST");
    expect(request.credentials).toBe("include");
    expect(headers.get("X-Genie-CSRF")).toBe("csrf-test");
    expect(headers.get("Idempotency-Key")).toBe("same-key");
    expect(headers.get("Last-Event-ID")).toBe("c:0");
    expect(JSON.parse(String(request.body))).toEqual({ content: "find dinner" });
    expect(lastId).toBe("c:1");
    expect(onEvent).toHaveBeenCalledTimes(1);
  });

  it("surfaces a stable safe readiness code before an SSE stream starts", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { code: "MODEL_PROVIDER_NOT_CONFIGURED", message: "safe" },
    }), { status: 503, headers: { "Content-Type": "application/json" } })));
    await expect(streamTurn({ conversationId: "c", message: "hi", idempotencyKey: "same-key", onEvent: vi.fn() }))
      .rejects.toBeInstanceOf(ProviderReadinessError);
  });
});
