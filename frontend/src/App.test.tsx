import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api/client";
import { parseJsonExact } from "./api/json";
import { createSseParser } from "./api/streaming";
import type { GenieEvent, GenieSession, PendingOrder } from "./types/api";

const apiMocks = vi.hoisted(() => ({
  currentSession: vi.fn(), startDemo: vi.fn(), login: vi.fn(), register: vi.fn(), logout: vi.fn(),
  listConversations: vi.fn(), createConversation: vi.fn(), getConversation: vi.fn(), listMessages: vi.fn(), listEvents: vi.fn(),
  streamTurn: vi.fn(),
  getPendingOrder: vi.fn(), approveOrder: vi.fn(), acknowledgeHighValue: vi.fn(), rejectOrder: vi.fn(),
  refreshCart: vi.fn(),
}));

vi.mock("./api/auth", () => ({ currentSession: apiMocks.currentSession, startDemo: apiMocks.startDemo, login: apiMocks.login, register: apiMocks.register, logout: apiMocks.logout }));
vi.mock("./api/conversations", () => ({ listConversations: apiMocks.listConversations, createConversation: apiMocks.createConversation, getConversation: apiMocks.getConversation, listMessages: apiMocks.listMessages, listEvents: apiMocks.listEvents }));
vi.mock("./api/approvals", () => ({ getPendingOrder: apiMocks.getPendingOrder, approveOrder: apiMocks.approveOrder, acknowledgeHighValue: apiMocks.acknowledgeHighValue, rejectOrder: apiMocks.rejectOrder }));
vi.mock("./api/cart", () => ({ refreshCart: apiMocks.refreshCart }));
vi.mock("./api/streaming", async () => {
  const actual = await vi.importActual<typeof import("./api/streaming")>("./api/streaming");
  return { ...actual, streamTurn: apiMocks.streamTurn };
});

import App from "./App";

const session: GenieSession = { authenticated: true, user_id: "user-1", email: null, city: "Pune", diet: "veg", default_budget_paise: 50000, allergens: [], session_expires_at: "2099-01-01T00:00:00Z", csrf_token: "csrf" };
const conversation = { id: "conversation-1", title: null, created_at: "2026-12-23T00:00:00Z", updated_at: "2026-12-23T00:00:00Z" };
const event = (id: string, sequence: number, name: string, payload: Record<string, unknown>): GenieEvent => ({ id, event: name, data: { conversation_id: conversation.id, turn_id: "turn-1", sequence, payload } });

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.currentSession.mockRejectedValue(new ApiError(401, "Your session has expired. Please sign in again."));
  apiMocks.startDemo.mockResolvedValue(session);
  apiMocks.listConversations.mockResolvedValue([]);
  apiMocks.createConversation.mockResolvedValue(conversation);
  apiMocks.getConversation.mockResolvedValue(conversation);
  apiMocks.listMessages.mockResolvedValue([]);
  apiMocks.listEvents.mockResolvedValue([]);
  apiMocks.getPendingOrder.mockResolvedValue({} as PendingOrder);
  apiMocks.approveOrder.mockResolvedValue({} as PendingOrder);
  apiMocks.acknowledgeHighValue.mockResolvedValue({} as PendingOrder);
  apiMocks.rejectOrder.mockResolvedValue({} as PendingOrder);
  apiMocks.refreshCart.mockResolvedValue({ cart_id: null, restaurant: null, items: [], item_count: 0, total_paise: 0 });
});

afterEach(cleanup);

describe("onboarding recovery and budget validation", () => {
  it("recovers from an expired previous session and starts a fresh demo without a stale alert", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("tab", { name: "Try demo" })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByText(/session expired/i)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start with demo" }));
    await screen.findByRole("textbox", { name: "Message Genie" });
    expect(apiMocks.startDemo).toHaveBeenCalledWith({
      city: "Bengaluru", diet: "veg", budget: "500", allergens: [],
    });
  });

  it("submits ₹500 as rupees with integer step validation", async () => {
    const user = userEvent.setup();
    render(<App />);
    const budget = await screen.findByRole("spinbutton", { name: /food budget/i }) as HTMLInputElement;
    expect(budget).toHaveAttribute("min", "1");
    expect(budget).toHaveAttribute("step", "1");
    expect(budget).toHaveAttribute("max", "92233720368547758");
    await user.click(screen.getByRole("button", { name: "Start with demo" }));
    await screen.findByRole("textbox", { name: "Message Genie" });
    expect(apiMocks.startDemo).toHaveBeenCalledWith(expect.objectContaining({ budget: "500" }));
  });

  it.each(["450", "1", "92233720368547758"]) (
    "accepts backend-valid integer budget ₹%s",
    async (value) => {
      const user = userEvent.setup();
      render(<App />);
      const budget = await screen.findByRole("spinbutton", { name: /food budget/i });
      await user.clear(budget);
      await user.type(budget, value);
      expect(budget).toBeValid();
      await user.click(screen.getByRole("button", { name: "Start with demo" }));
      await screen.findByRole("textbox", { name: "Message Genie" });
      expect(apiMocks.startDemo).toHaveBeenCalledWith(expect.objectContaining({ budget: value }));
    },
  );

  it("keeps invalid and empty required budgets from submitting", async () => {
    const user = userEvent.setup();
    render(<App />);
    const budget = await screen.findByRole("spinbutton", { name: /food budget/i }) as HTMLInputElement;
    await user.clear(budget);
    await user.type(budget, "0");
    expect(budget).toBeInvalid();
    expect(budget.validationMessage).toMatch(/whole-number budget/i);
    await user.click(screen.getByRole("button", { name: "Start with demo" }));
    expect(apiMocks.startDemo).not.toHaveBeenCalled();
    await user.clear(budget);
    expect(budget).toBeInvalid();
    await user.click(screen.getByRole("button", { name: "Start with demo" }));
    expect(apiMocks.startDemo).not.toHaveBeenCalled();
  });

  it("clears an old mode error while preserving real authentication errors", async () => {
    const user = userEvent.setup();
    apiMocks.startDemo.mockRejectedValueOnce(new Error("Demo request failed"));
    apiMocks.login.mockRejectedValueOnce(new Error("Email or password was not accepted."));
    render(<App />);
    await screen.findByRole("button", { name: "Start with demo" });
    await user.click(screen.getByRole("button", { name: "Start with demo" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Demo request failed");
    await user.click(screen.getByRole("tab", { name: "Sign in" }));
    expect(screen.queryByText("Demo request failed")).not.toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Email" }), "person@example.test");
    await user.type(screen.getByLabelText("Password"), "correct-horse-battery-staple");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Email or password was not accepted.");
    await user.click(screen.getByRole("tab", { name: "Register" }));
    expect(screen.queryByText("Email or password was not accepted.")).not.toBeInTheDocument();
  });

  it.each([
    ["MODEL_PROVIDER_NOT_CONFIGURED", "AI provider is not configured"],
    ["MODEL_PROVIDER_AUTH_FAILED", "rejected its server-side credentials"],
    ["MODEL_PROVIDER_RATE_LIMITED", "rate-limiting requests"],
    ["MODEL_CONFIGURATION_INVALID", "provider settings are invalid"],
    ["MODEL_PROVIDER_REQUEST_REJECTED", "provider rejected the request"],
    ["MODEL_PROVIDER_UNAVAILABLE", "AI provider is unavailable right now"],
    ["INVALID_MODEL_RESPONSE", "AI provider is unavailable right now"],
  ])("shows %s as an actionable service notice", async (errorCode, message) => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:9", 9, "assistant_completed", {
        status: "error", error_code: errorCode, message: "internal fallback",
      }));
      return "conversation-1:9";
    });
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Find dinner{enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText("internal fallback")).not.toBeInTheDocument();
  });
});

describe("chat turn lifecycle", () => {
  it("renders menu facts from the MCP result and keeps assistant prose separate", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "tool_call_completed", {
        tool: "get_menu",
        ok: true,
        result: {
          restaurant: { id: "R1", name: "Masala Kitchen 17", accepting_orders: true },
          dishes: [
            { id: "D1", name: "Dabeli (Regular)", price_paise: 11500, rating: 3.0, veg_type: "veg" },
            { id: "D2", name: "Dabeli (Combo)", price_paise: 9200, rating: 4.1, veg_type: "veg" },
            { id: "D3", name: "Pani Puri (Regular)", price_paise: 8000, rating: 4.0, veg_type: "veg" },
          ],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed",
        message: "I found options in the current menu. The menu cards show the exact dish names, prices, ratings, and availability returned by the ordering service.",
      }));
      return "conversation-1:2";
    });
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Show the menu{enter}");

    expect(await screen.findByRole("heading", { name: "Masala Kitchen 17" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Dabeli (Regular)" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Dabeli (Combo)" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Pani Puri (Regular)" })).toBeInTheDocument();
    expect(screen.getByText("₹115")).toBeInTheDocument();
    expect(screen.getByText(/★ 3\.0/)).toBeInTheDocument();
    expect(screen.queryByText(/Dabeli \(Large\)|Pani Puri \(Special\)|4\.9|4\.7/)).not.toBeInTheDocument();
  });

  it("renders ordinary and very large get_menu prices through the real SSE parser", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);

    // Raw event text exactly as the BFF sends it. createSseParser uses
    // parseJsonExact internally, so price_paise arrives as an exact string.
    const rawEvent = [
      "event: tool_call_completed",
      'data: {"conversation_id":"conversation-1","turn_id":"turn-1","sequence":3,"payload":{"tool":"get_menu","ok":true,"result":{"restaurant":{"id":"R1","name":"Masala Kitchen 17","accepting_orders":true},"dishes":[{"id":"D1","name":"Dabeli (Regular)","price_paise":11500,"rating":3.0,"veg_type":"veg"},{"id":"D2","name":"Feast Platter","price_paise":900719925474099101,"rating":4.5,"veg_type":"veg"}]}}}',
      "",
      "",
    ].join("\n");
    const parsed: GenieEvent[] = [];
    const parser = createSseParser((parsedEvent) => parsed.push(parsedEvent));
    parser.feed(rawEvent, true);
    expect(parsed).toHaveLength(1);
    const payload = parsed[0]?.data.payload as { result?: { dishes?: Array<{ price_paise?: unknown }> } };
    expect(payload.result?.dishes?.[0]?.price_paise).toBe("11500");
    expect(payload.result?.dishes?.[1]?.price_paise).toBe("900719925474099101");

    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(parsed[0]!);
      options.onEvent(event("conversation-1:4", 4, "assistant_completed", {
        status: "completed",
        message: "I found options in the current menu.",
      }));
      return "conversation-1:4";
    });

    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Show the menu{enter}");

    expect(await screen.findByRole("heading", { name: "Masala Kitchen 17" })).toBeInTheDocument();
    expect(await screen.findByText("₹115")).toBeInTheDocument();
    expect(screen.getByText("₹9,007,199,254,740,991.01")).toBeInTheDocument();
    expect(screen.queryByText("—")).not.toBeInTheDocument();
  });

  it("keeps a confirmed cart mutation visible and offers authoritative refresh after model failure", async () => {
    const user = userEvent.setup();
    const currentCart = {
      cart_id: "cart-1",
      restaurant: { id: "R1", name: "Masala Kitchen 17" },
      items: [{ dish_id: "D1", name: "Kadai Paneer (Special)", quantity: 1, line_total_paise: 22800 }],
      item_count: 1,
      total_paise: 22800,
    };
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.refreshCart.mockResolvedValue(currentCart);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "tool_call_completed", { tool: "add_to_cart", ok: true }));
      options.onEvent(event("conversation-1:2", 2, "cart_updated", { cart: currentCart }));
      options.onEvent(event("conversation-1:3", 3, "assistant_completed", {
        status: "error", error_code: "MODEL_PROVIDER_UNAVAILABLE",
      }));
      return "conversation-1:3";
    });
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Add the paneer{enter}");

    expect(await screen.findByRole("alert")).toHaveTextContent("cart update was confirmed");
    expect(screen.getByText("Kadai Paneer (Special)")).toBeInTheDocument();
    expect(screen.getAllByText("₹228")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Refresh cart" }));
    await screen.findByText("Cart refreshed from the ordering service.");
    expect(apiMocks.refreshCart).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/your cart is empty/i)).not.toBeInTheDocument();
  });

  it("synchronously rejects overlapping Enter and form submissions", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockReturnValue(new Promise(() => undefined));
    render(<App />);
    const input = await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(input, "hi");
    fireEvent.keyDown(input, { key: "Enter", shiftKey: false });
    fireEvent.submit(input.closest("form")!);
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    expect(apiMocks.streamTurn).toHaveBeenCalledTimes(1);
    expect(apiMocks.streamTurn.mock.calls[0]?.[0].idempotencyKey).toMatch(/^[0-9a-f-]{36}$/i);
  });

  it("allows the same text again after the prior turn completes", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event(`conversation-1:${apiMocks.streamTurn.mock.calls.length}`, apiMocks.streamTurn.mock.calls.length, "assistant_completed", {
        status: "completed", message: "Ready.",
      }));
      return `conversation-1:${apiMocks.streamTurn.mock.calls.length}`;
    });
    render(<App />);
    const input = await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(input, "hi{enter}");
    await vi.waitFor(() => expect(apiMocks.streamTurn).toHaveBeenCalledTimes(1));
    await user.type(input, "hi{enter}");
    await vi.waitFor(() => expect(apiMocks.streamTurn).toHaveBeenCalledTimes(2));
    expect(apiMocks.streamTurn.mock.calls[0]?.[0].message).toBe("hi");
    expect(apiMocks.streamTurn.mock.calls[1]?.[0].message).toBe("hi");
    expect(apiMocks.streamTurn.mock.calls[0]?.[0].idempotencyKey).not.toBe(apiMocks.streamTurn.mock.calls[1]?.[0].idempotencyKey);
  });

  it("retains the same idempotency key for explicit provider readiness retry", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockRejectedValueOnce(new (await import("./api/streaming")).ProviderReadinessError("MODEL_PROVIDER_NOT_CONFIGURED"));
    apiMocks.streamTurn.mockImplementationOnce(async () => undefined);
    render(<App />);
    const input = await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(input, "hi{enter}");
    const retry = await screen.findByRole("button", { name: "Retry this message" });
    const firstKey = apiMocks.streamTurn.mock.calls[0]?.[0].idempotencyKey;
    await user.click(retry);
    expect(apiMocks.streamTurn).toHaveBeenCalledTimes(2);
    expect(apiMocks.streamTurn.mock.calls[1]?.[0].idempotencyKey).toBe(firstKey);
    expect(screen.queryByText("hi", { selector: ".message-bubble" })).not.toBeInTheDocument();
  });

  it("starts a demo, submits a message, renders deltas and tool activity once", async () => {
    const user = userEvent.setup();
    let finishStream: ((value: string) => void) | undefined;
    let captured: Parameters<typeof apiMocks.streamTurn>[0] | undefined;
    apiMocks.streamTurn.mockImplementation((options) => {
      captured = options;
      options.onEvent(event("conversation-1:1", 1, "assistant_delta", { delta: "Hello" }));
      options.onEvent(event("conversation-1:1", 1, "assistant_delta", { delta: "Hello" }));
      options.onEvent(event("conversation-1:2", 2, "tool_call_started", { tool: "search_restaurants" }));
      return new Promise((resolve) => { finishStream = resolve; });
    });
    apiMocks.listMessages.mockResolvedValue([{ id: "assistant-db", conversation_id: conversation.id, sequence: 2, role: "assistant", content: "I found dinner options.", created_at: "2026-12-23T00:00:00Z" }]);
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    const input = screen.getByRole("textbox", { name: "Message Genie" });
    await user.type(input, "Find dinner{enter}");
    expect(await screen.findByText("Hello")).toBeInTheDocument();
    expect(screen.getByText("Genie is finding restaurants…")).toBeInTheDocument();
    expect(captured?.idempotencyKey).toMatch(/^[0-9a-f-]{36}$/i);
    expect(captured?.message).toBe("Find dinner");
    expect(screen.getAllByText("Hello")).toHaveLength(1);
    await act(async () => {
      captured?.onEvent(event("conversation-1:3", 3, "tool_call_completed", { tool: "search_restaurants", ok: true }));
      captured?.onEvent(event("conversation-1:4", 4, "assistant_completed", { status: "completed", message: "I found dinner options." }));
      finishStream?.("conversation-1:4");
    });
    expect(await screen.findByText("I found dinner options.")).toBeInTheDocument();
    expect(apiMocks.streamTurn).toHaveBeenCalledTimes(1);
  });

  it("reconnects with the same idempotency key and last event id", async () => {
    const user = userEvent.setup();
    const requests: Array<{ idempotencyKey: string; afterEventId?: string; onEvent: (event: GenieEvent) => void }> = [];
    apiMocks.streamTurn.mockImplementationOnce(async (options) => {
      requests.push(options);
      options.onEvent(event("conversation-1:7", 7, "assistant_delta", { delta: "Checking" }));
      throw new (await import("./api/streaming")).StreamInterruptedError("The stream disconnected. You can reconnect safely.", "conversation-1:7");
    }).mockImplementationOnce(async (options) => {
      requests.push(options);
      return "conversation-1:8";
    });
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Check my cart{enter}");
    await screen.findByRole("button", { name: "Reconnect safely" });
    await user.click(screen.getByRole("button", { name: "Reconnect safely" }));
    expect(screen.queryByRole("button", { name: "Reconnect safely" })).not.toBeInTheDocument();
    expect(requests).toHaveLength(2);
    expect(requests[1]?.idempotencyKey).toBe(requests[0]?.idempotencyKey);
    expect(requests[1]?.afterEventId).toBe("conversation-1:7");
  });

  it("runs the normal-value preview through explicit review and authenticated approval", async () => {
    const user = userEvent.setup();
    const placed: PendingOrder = {
      id: "pending-normal",
      summary: { restaurant: { name: "Test Kitchen" }, items: [], total_paise: 200000 },
      total_paise: 200000,
      currency: "INR",
      expires_at: "2099-01-01T00:00:00Z",
      status: "PLACED",
      approval_required: false,
      high_value_acknowledgement_required: false,
      order_id: "order-normal",
    };
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.approveOrder.mockResolvedValue(placed);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "order_preview", {
        preview: {
          pending_order_id: "pending-normal",
          approval_status: "PENDING_APPROVAL",
          total_paise: 200000,
          expires_at: "2099-01-01T00:00:00Z",
          restaurant: { name: "Test Kitchen" },
          items: [],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed", message: "This preview is not placed yet.",
      }));
      return "conversation-1:2";
    });

    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview my order{enter}");
    await user.click(await screen.findByRole("button", { name: "Review order" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("₹2,000");
    expect(apiMocks.approveOrder).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Place order" }));

    expect(apiMocks.approveOrder).toHaveBeenCalledWith("pending-normal");
    expect(apiMocks.acknowledgeHighValue).not.toHaveBeenCalled();
    expect(await screen.findByText("Order placed")).toBeInTheDocument();
    expect(screen.getByText(/ordering service placed your order/i)).toBeInTheDocument();
  });

  it("preserves exact paise from SSE preview through the final high-value acknowledgement dialog", async () => {
    const user = userEvent.setup();
    const previewEvents: GenieEvent[] = [];
    const parser = createSseParser((parsed) => previewEvents.push(parsed));
    parser.feed(
      'event: order_preview\ndata: {"conversation_id":"conversation-1","turn_id":"turn-1","sequence":1,"payload":{"preview":{"pending_order_id":"pending-huge","approval_status":"PENDING_APPROVAL","total_paise":900719925474099101,"expires_at":"2099-01-01T00:00:00Z","restaurant":{"name":"Test Kitchen"},"items":[{"dish_id":"D1","name":"Feast platter","quantity":1,"unit_price_paise":900719925474099101,"line_total_paise":900719925474099101}]}}}\n\n',
      true,
    );
    const awaitingAck = parseJsonExact<PendingOrder>(
      '{"id":"pending-huge","summary":{"restaurant":{"name":"Test Kitchen"},"items":[{"dish_id":"D1","name":"Feast platter","quantity":1,"unit_price_paise":900719925474099101,"line_total_paise":900719925474099101}],"total_paise":900719925474099101},"total_paise":900719925474099101,"currency":"INR","expires_at":"2099-01-01T00:00:00Z","status":"AWAITING_HIGH_VALUE_ACK","approval_required":false,"high_value_acknowledgement_required":true,"order_id":null}',
    );
    const placed = parseJsonExact<PendingOrder>(
      '{"id":"pending-huge","summary":{"restaurant":{"name":"Test Kitchen"},"items":[{"dish_id":"D1","name":"Feast platter","quantity":1,"unit_price_paise":900719925474099101,"line_total_paise":900719925474099101}],"total_paise":900719925474099101},"total_paise":900719925474099101,"currency":"INR","expires_at":"2099-01-01T00:00:00Z","status":"PLACED","approval_required":false,"high_value_acknowledgement_required":false,"order_id":"order-huge"}',
    );
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.approveOrder.mockResolvedValue(awaitingAck);
    apiMocks.acknowledgeHighValue.mockResolvedValue(placed);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      for (const parsed of previewEvents) options.onEvent(parsed);
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed", message: "This preview is not placed yet.",
      }));
      return "conversation-1:2";
    });

    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview my feast{enter}");
    await user.click(await screen.findByRole("button", { name: "Review order" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Payable amount: ₹9,007,199,254,740,991.01");
    await user.click(screen.getByRole("button", { name: "Place order" }));
    expect(apiMocks.approveOrder).toHaveBeenCalledWith("pending-huge");

    await user.click(await screen.findByRole("button", { name: "Review acknowledgement" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Payable amount: ₹9,007,199,254,740,991.01");
    await user.click(screen.getByRole("button", { name: "Acknowledge and place order" }));
    expect(apiMocks.acknowledgeHighValue).toHaveBeenCalledWith("pending-huge");
    expect(await screen.findByText("Order placed")).toBeInTheDocument();
  });

  it("shows fractional rupee preview totals exactly through the dialog", async () => {
    const user = userEvent.setup();
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "order_preview", {
        preview: {
          pending_order_id: "pending-fraction",
          approval_status: "PENDING_APPROVAL",
          total_paise: "123456789",
          expires_at: "2099-01-01T00:00:00Z",
          restaurant: { name: "Test Kitchen" },
          items: [{ dish_id: "D1", name: "Feast", quantity: 1, line_total_paise: "123456789" }],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", { status: "completed", message: "Preview." }));
      return "conversation-1:2";
    });
    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview something{enter}");
    await user.click(await screen.findByRole("button", { name: "Review order" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Payable amount: ₹1,234,567.89");
  });

  it.each([
    ["OUTCOME_UNKNOWN", /The ordering service could not confirm the result/],
    ["PLACED", /The ordering service placed your order/],
    ["EXPIRED", /This preview has expired or its expiry could not be verified/],
    ["REJECTED", /This preview was rejected or superseded/],
  ])("refreshes the pending order from the status endpoint after a failed approval (%s)", async (status, marker) => {
    const user = userEvent.setup();
    const pending: PendingOrder = {
      id: "pending-fail",
      summary: { restaurant: { name: "Test Kitchen" }, items: [] },
      total_paise: 200000,
      currency: "INR",
      expires_at: "2099-01-01T00:00:00Z",
      status: "PENDING_APPROVAL",
      approval_required: true,
      high_value_acknowledgement_required: false,
      order_id: null,
    };
    const refreshed: PendingOrder = { ...pending, status };
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "order_preview", {
        preview: {
          pending_order_id: "pending-fail",
          approval_status: "PENDING_APPROVAL",
          total_paise: 200000,
          expires_at: "2099-01-01T00:00:00Z",
          restaurant: { name: "Test Kitchen" },
          items: [],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed", message: "Preview ready.",
      }));
      return "conversation-1:2";
    });
    apiMocks.approveOrder.mockRejectedValue(new Error("Order placement rejected"));
    apiMocks.getPendingOrder.mockResolvedValue(refreshed);

    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview my order{enter}");
    await user.click(await screen.findByRole("button", { name: "Review order" }));
    await user.click(screen.getByRole("button", { name: "Place order" }));
    expect(apiMocks.approveOrder).toHaveBeenCalledWith("pending-fail");
    expect(apiMocks.getPendingOrder).toHaveBeenCalledWith("pending-fail");
    expect(await screen.findByText(marker)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });

  it("requires and submits separate high-value acknowledgement after normal approval", async () => {
    const user = userEvent.setup();
    const awaitingAck: PendingOrder = {
      id: "pending-high",
      summary: { restaurant: { name: "Test Kitchen" }, items: [], total_paise: 200001 },
      total_paise: 200001,
      currency: "INR",
      expires_at: "2099-01-01T00:00:00Z",
      status: "AWAITING_HIGH_VALUE_ACK",
      approval_required: false,
      high_value_acknowledgement_required: true,
      order_id: null,
    };
    const placed: PendingOrder = { ...awaitingAck, status: "PLACED", order_id: "order-high", high_value_acknowledgement_required: false };
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.approveOrder.mockResolvedValue(awaitingAck);
    apiMocks.acknowledgeHighValue.mockResolvedValue(placed);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "order_preview", {
        preview: {
          pending_order_id: "pending-high",
          approval_status: "PENDING_APPROVAL",
          total_paise: 200001,
          expires_at: "2099-01-01T00:00:00Z",
          restaurant: { name: "Test Kitchen" },
          items: [],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed", message: "Review the preview.",
      }));
      return "conversation-1:2";
    });

    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview my order{enter}");
    await user.click(await screen.findByRole("button", { name: "Review order" }));
    await user.click(screen.getByRole("button", { name: "Place order" }));
    expect(apiMocks.approveOrder).toHaveBeenCalledWith("pending-high");
    expect(apiMocks.acknowledgeHighValue).not.toHaveBeenCalled();

    await user.click(await screen.findByRole("button", { name: "Review acknowledgement" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("₹2,000.01");
    expect(apiMocks.acknowledgeHighValue).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Acknowledge and place order" }));

    expect(apiMocks.acknowledgeHighValue).toHaveBeenCalledWith("pending-high");
    expect(await screen.findByText("Order placed")).toBeInTheDocument();
  });

  it("refreshes unknown placement status with a read only GET and never retries placement", async () => {
    const user = userEvent.setup();
    const unknown: PendingOrder = {
      id: "pending-unknown",
      summary: { restaurant: { name: "Test Kitchen" }, items: [] },
      total_paise: 50000,
      currency: "INR",
      expires_at: "2099-01-01T00:00:00Z",
      status: "OUTCOME_UNKNOWN",
      approval_required: false,
      high_value_acknowledgement_required: false,
      order_id: null,
    };
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    apiMocks.getPendingOrder.mockResolvedValue(unknown);
    apiMocks.streamTurn.mockImplementation(async (options) => {
      options.onEvent(event("conversation-1:1", 1, "order_preview", {
        preview: {
          pending_order_id: "pending-unknown",
          approval_status: "OUTCOME_UNKNOWN",
          total_paise: 50000,
          expires_at: "2099-01-01T00:00:00Z",
          restaurant: { name: "Test Kitchen" },
          items: [],
        },
      }));
      options.onEvent(event("conversation-1:2", 2, "assistant_completed", {
        status: "completed", message: "The order outcome is unknown.",
      }));
      return "conversation-1:2";
    });

    render(<App />);
    await user.type(await screen.findByRole("textbox", { name: "Message Genie" }), "Preview my order{enter}");
    expect(await screen.findByText(/manual resolution is required/i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Refresh status" }));

    expect(apiMocks.getPendingOrder).toHaveBeenCalledWith("pending-unknown");
    expect(apiMocks.approveOrder).not.toHaveBeenCalled();
    expect(apiMocks.acknowledgeHighValue).not.toHaveBeenCalled();
    expect(apiMocks.rejectOrder).not.toHaveBeenCalled();
    expect(apiMocks.streamTurn).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("alert")).toHaveTextContent(/no retry was made/i);
  });
});
